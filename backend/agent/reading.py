"""Per-disease reading for the post-ranking summary (docs/summary-plan.md §2, §3.4; T141, T145).

For each of the first listed diseases that has passages, one Qwen4 request copies verbatim the sentences the
doctor of this case should read (agent.quotes checks them); the supervisor then writes the summary from the
checked quotes only. Patterns copied, with what changed listed in docs/summary-plan.md §2:
- the graph is LangGraph's orchestrator-worker with `Send` (https://docs.langchain.com/oss/python/langgraph/
  workflows-agents, graph-api-send-command): a conditional edge from START returns one `Send` per disease, the worker
  returns `{"notes": [...]}`, and `operator.add` gathers them. There is no reduce node: the supervisor writes in its
  next turn, streamed and guarded (T128);
- the worker follows GraphRAG global search's map step (`_map_response_single_batch`, MIT): a failed call gives an
  empty result instead of failing the turn, marked `failed` here for E6;
- `notes_block` follows GraphRAG's `_reduce_response`: drop score <= 0, sort by score, add until `max_note_tokens`.
  Diseases keep their deterministic rank order (principle #5); the score sorts quotes within one disease;
- the output fields follow LangChain's `Citation{source_id, quote}` (how_to/qa_citations, MIT) and the verbatim
  content selection of Attribute First, then Generate (Apache-2.0).
"""

import operator
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, Field

from agent.quotes import check_quotes
from agent.state import CONFIG, effective_findings, finding_concept, finding_state, listed_suggestions
from core.llm import invoke_json
from kb.ingest.chunking import count_tokens
from kb.search import literature

SUMMARY = CONFIG["summary"]
READ_PROMPT = (Path(__file__).with_name("prompts") / "reading.md").read_text(encoding="utf-8").replace(
    "{max_words}", str(SUMMARY["reading"]["max_words"]))


class QuoteOut(BaseModel):           # field names after LangChain's Citation{source_id, quote}
    source_id: int = Field(description="Số trong ngoặc vuông của Document chứa câu chép.")
    quote: str = Field(description="Câu chép NGUYÊN VĂN: một đoạn liền mạch, chép đúng từng chữ từ Document đó.")
    finding_ids: list[str] = Field(default=[], description="finding_id của các biểu hiện trong ca mà câu chép nói tới; "
                                                           "[] nếu không có.")
    score: int = Field(description="Mức quan trọng 0–100 của câu chép với bác sĩ đang xem ca này (GraphRAG).")


class ReadOut(BaseModel):
    quotes: list[QuoteOut]


class Reading(TypedDict):            # one Send payload (JSON only: the case thread is checkpointed)
    disease_id: str
    disease_name: str
    findings: str                    # findings_text(case), the same for every disease
    finding_ids: list[str]           # the finding_id of every line of `findings` (closed set for check_quotes)
    passages: list[dict]             # [{"chunk_id", "role", "source", "section_path", "text"}]; text = display_text
                                     # with whitespace collapsed to one space: the reader sees, and quotes are checked
                                     # against, exactly this text


class ReadingState(TypedDict, total=False):
    readings: list[Reading]
    notes: Annotated[list[dict], operator.add]


def _top(ranking: Mapping) -> list[dict]:
    return listed_suggestions(ranking)[:SUMMARY["diseases"]]


def _name(s: Mapping) -> str:
    return s["disease_name"] or s["disease_id"]


def _used(case: Mapping) -> list:
    return [v for v in effective_findings(case) if not v.excluded]


def findings_text(case: Mapping) -> str:
    """Every finding the doctor kept, with its state, so the reader sees absent findings and relatives' findings."""
    return "\n".join(f'- {v.finding_id} | "{v.phrase}" — {finding_state(v.model_dump(mode="json"))} | '
                     f"{finding_concept(v)}" for v in _used(case))


def reading_input(case: Mapping, ranking: Mapping) -> ReadingState:
    """One Reading per first listed disease that has passages, in rank order."""
    top = _top(ranking)
    found = literature.find_sections([s["disease_id"] for s in top], SUMMARY["sections"]) if top else {}
    findings, finding_ids = findings_text(case), [v.finding_id for v in _used(case)]
    readings = [Reading(disease_id=s["disease_id"], disease_name=_name(s), findings=findings, finding_ids=finding_ids,
                        passages=[{"chunk_id": p.chunk_id, "role": p.section_role, "source": p.source,
                                   "section_path": p.section_path, "text": " ".join(p.display_text.split())}
                                  for p in found[s["disease_id"]]])
                for s in top if found.get(s["disease_id"])]
    return {"readings": readings}


def fan_out(state: ReadingState) -> list[Send]:
    return [Send("read_disease", r) for r in state["readings"]]


def _human(r: Reading) -> str:
    words = SUMMARY["words"]
    docs = [f"Document [{p['chunk_id']}] ({words[p['role']]} · {p['source']} · {' > '.join(p['section_path'])}): "
            f"{p['text']}" for p in r["passages"]]
    return "\n".join([
        "# Biểu hiện của ca (finding_id | cụm máy tách — trạng thái | khái niệm HPO)", r["findings"], "",
        f"# Bệnh: {r['disease_name']} ({r['disease_id']})", *docs, "",
        "# Nhắc lại",
        f"Chép nguyên văn những câu bác sĩ của ca này nên đọc về {r['disease_name']}; trả quotes theo lược đồ."])


def read_disease(r: Reading) -> dict:
    """The map worker: 1 request (+1 retry); a failed call is an empty, `failed` note, never a failed turn."""
    usage: dict = {}
    cfg = SUMMARY["reading"]
    out = invoke_json(READ_PROMPT, _human(r), ReadOut, thinking=False, timeout=cfg["timeout"], model=cfg["model"],
                      usage=usage, name="read_disease")
    if out is None:
        return {"notes": [{"disease_id": r["disease_id"], "quotes": [], "rejected": 0, "failed": True, "usage": usage}]}
    quotes, rejected = check_quotes(out, {p["chunk_id"]: p["text"] for p in r["passages"]}, set(r["finding_ids"]))
    return {"notes": [{"disease_id": r["disease_id"], "quotes": quotes, "rejected": rejected, "failed": False,
                       "usage": usage}]}


reading_graph = (
    StateGraph(ReadingState)
    .add_node("read_disease", read_disease)
    .add_conditional_edges(START, fan_out, ["read_disease"])
    .add_edge("read_disease", END)
    .compile()   # no checkpointer argument: nested in a tool it uses the case's checkpointer, like analysis_graph
)


def notes_block(case: Mapping, ranking: Mapping, notes: list[dict]) -> str:
    """The checked quotes of the first listed diseases, for the supervisor's summary; "" when none is listed.
    GraphRAG's reduce input: score > 0, by score, up to `max_note_tokens`; diseases in rank order."""
    top = _top(ranking)
    if not top:
        return ""
    words, budget = SUMMARY["words"], SUMMARY["reading"]["max_note_tokens"]
    views = {v.finding_id: v for v in effective_findings(case)}
    by_disease = {n["disease_id"]: n for n in notes}
    lines, used, full = [words["header"]], 0, False
    for s in top:
        lines.append(f"## {_name(s)} ({s['disease_id']})")
        note = by_disease.get(s["disease_id"])
        kept = sorted((q for q in (note or {}).get("quotes", []) if q["score"] > 0), key=lambda q: -q["score"])
        added = 0
        for q in kept:
            if full:
                break
            line = f'- [CHUNK:{q["chunk_id"]}] "{q["quote"]}"'
            related = [f'"{views[f].phrase}" ({finding_state(views[f].model_dump(mode="json"))})'
                       for f in q["finding_ids"] if f in views]
            if related:
                line += f" — {words['related']} " + "; ".join(related)
            tokens = count_tokens(line)
            if used + tokens > budget:
                full = True
                break
            lines.append(line)
            used += tokens
            added += 1
        if not added:
            lines.append(words["no_passages"] if note is None else words["read_failed"] if note["failed"]
                         else words["over_budget"] if kept else words["no_quotes"])
    lines.append(words["footer"])
    return "\n".join(lines)
