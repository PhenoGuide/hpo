"""E6: measure the post-ranking summary (docs/summary-plan.md §4, T145). Structure copied from E4 (evals/e4/run.py).

    python -m evals.e6.run --split dev [--limit N] [--read-only]   # per case: read (0–5 Qwen4), then the real
                                                                   # supervisor writes (1 DeepSeek, +1 per guard
                                                                   # rewrite); --read-only stops after reading
    python -m evals.e6.run --from <file> [--langfuse]               # re-judge (Qwen4, only sentences not judged by
                                                                   # this judge prompt) and report; never reads or
                                                                   # writes again

Per case, computed in code: quote_rejected_rate (quotes the check dropped / quotes the reader returned),
reader_failed_rate (failed readings / readings), empty_reading_rate (readings without a kept quote / readings that
did not fail; shown only), cited_outside_notes ([CHUNK:n] of the summary that no checked quote has; must be 0),
restatement (summaries containing a phrase of config.toml [restatement]). Rates are pooled over cases with
bootstrap_ratio_ci. Each case also keeps its time, tokens and real requests by model.
Judged (Qwen4, `judge_model` of evals/e5/config.toml, batches of 8 like E4): faithfulness = summary sentences with a
[CHUNK:n] that the cited quotes and their passages support. Calibrate the judge with `python -m evals.e6.calibrate`.
A new run (without --read-only) judges and logs to Langfuse (dataset of E4) once written.
"""

import argparse
import asyncio
import hashlib
import json
import re
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langfuse import Evaluation, get_client
from pydantic import BaseModel

from evals.common import langfuse_run as lr  # first: sends this process's traces to env 'eval'
from agent.analysis import analysis_result
from agent.reading import READ_PROMPT, SUMMARY, reading_graph, reading_input
from agent.state import finding_rows
from agent.supervisor import SUPERVISOR_PROMPT, build_supervisor
from agent.tools import case_ranking
from core.llm import invoke_json
from evals.common.provenance import git_version
from evals.common.stats import bootstrap_ratio_ci
from evals.e4.dataset import DATASET, LANGFUSE_DATASET, load_rows
from evals.e5 import run as e5
from evals.e5.dataset import sha1
from phenotype.schema import Analysis

HERE = Path(__file__).parent
RESULTS = HERE / "results"
CONFIG = tomllib.loads((HERE / "config.toml").read_text(encoding="utf-8"))
RATES = ("quote_rejected_rate", "reader_failed_rate", "empty_reading_rate", "faithfulness")
CHUNK = re.compile(r"CHUNK:(\d+)")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
FAITH_PROMPT = (HERE / "prompts" / "faithfulness.md").read_text(encoding="utf-8")
FAITH_BATCH = 8


class Faith(BaseModel):
    index: int
    supported: bool


class FaithOut(BaseModel):
    judgements: list[Faith]


def version(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


class Requests(BaseCallbackHandler):
    """Real chat requests and tokens by model, for the supervisor's turn."""

    def __init__(self):
        self.by_model: dict[str, dict] = {}

    def _row(self, kwargs) -> dict:
        meta = kwargs.get("metadata") or {}
        model = meta.get("ls_model_name") or (kwargs.get("invocation_params") or {}).get("model", "?")
        return self.by_model.setdefault(model, {"requests": 0, "input_tokens": 0, "output_tokens": 0})

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._row(kwargs)["requests"] += 1
        self._last = self._row(kwargs)

    def on_llm_end(self, response, *, run_id, **kwargs):
        for gens in response.generations:
            for g in gens:
                meta = getattr(getattr(g, "message", None), "usage_metadata", None) or {}
                for k in ("input_tokens", "output_tokens"):
                    self._last[k] += meta.get(k, 0)


def values_of(row: dict) -> dict:
    """The case as analyze_findings leaves it (E4's explain, plus analysis_flags that analysis_result reads)."""
    a = Analysis.model_validate(row["analysis"])
    values = {"description": a.text, "hpo_release": a.hpo_release, "findings": finding_rows(a), "remaps": {},
              "edits": {}, "notes": {}, "analysis_flags": {"split_failed": False, "choose_failed": False}}
    values["ranking"] = case_ranking(values).model_dump(mode="json")
    return values


# One event loop for the whole run: langchain_openai shares one async HTTP client per process, and a client
# used under a loop that asyncio.run already closed fails on the next case ('Event loop is closed').
LOOP = asyncio.new_event_loop()

def run_case(row: dict, read_only: bool) -> dict:
    values = values_of(row)
    t0 = time.perf_counter()
    reading = reading_input(values, values["ranking"])
    notes = reading_graph.invoke(reading)["notes"] if reading["readings"] else []
    readings = reading["readings"]
    case = {"id": row["id"], "seconds_read": round(time.perf_counter() - t0, 2), "notes": notes,
            # What the reader saw, kept for the judge: each passage with its disease, and each finding line
            # ('- id | "phrase" — state | concept', findings_text) by id.
            "sources": {str(p["chunk_id"]): {"disease_name": r["disease_name"], "text": p["text"]}
                        for r in readings for p in r["passages"]},
            "findings": {line[2:].split(" | ")[0]: line[2:].split(" | ")[1]
                         for line in (readings[0]["findings"].splitlines() if readings else [])},
            "readers": {"requests": sum(n["usage"].get("requests", 0) for n in notes),
                        "input_tokens": sum(n["usage"].get("input_tokens", 0) for n in notes),
                        "output_tokens": sum(n["usage"].get("output_tokens", 0) for n in notes)}}
    if read_only:
        return case
    # The supervisor's turn right after analyze_findings, as in the app (summary-plan §3.1).
    from ranking.schema import Ranking
    tool_text = analysis_result(values, Ranking.model_validate(values["ranking"]), notes)
    messages = [HumanMessage(values["description"]),
                AIMessage(content="", tool_calls=[{"id": "e6", "name": "analyze_findings", "args": {}}]),
                ToolMessage(tool_text, tool_call_id="e6")]
    counter = Requests()
    t1 = time.perf_counter()
    out = LOOP.run_until_complete(build_supervisor().ainvoke({**values, "messages": messages}, {"callbacks": [counter]}))
    case["seconds_write"] = round(time.perf_counter() - t1, 2)
    case["summary"] = out["messages"][-1].text
    case["writer"] = counter.by_model
    return case


# ---------- judge

def claims_of(case: dict) -> list[dict]:
    """The summary's sentences that cite at least one [CHUNK:n] (split on . ! ? and line breaks), with their evidence."""
    quotes = {}
    for n in case["notes"]:
        for q in n["quotes"]:
            quotes.setdefault(str(q["chunk_id"]), []).append(q)
    out = []
    for text in SENTENCE_END.split(case.get("summary") or ""):
        text = text.strip().lstrip("-*• ").strip()
        cited = list(dict.fromkeys(CHUNK.findall(text)))
        if not cited:
            continue
        evidence = []
        for c in cited:
            source = case["sources"].get(c)
            mentions = [[case["findings"].get(f, f) for f in q["finding_ids"]] for q in quotes.get(c, [])]
            evidence.append({"chunk": c, "disease_name": source["disease_name"] if source else None,
                             "quotes": [q["quote"] for q in quotes.get(c, [])], "mentions": mentions,
                             "passage": source["text"] if source else None})
        out.append({"key": sha1(case["id"] + text), "text": text, "evidence": evidence})
    return out


def evidence_text(claim: dict) -> str:
    lines = []
    for e in claim["evidence"]:
        lines.append(f"  [CHUNK:{e['chunk']}] disease: {e['disease_name'] or '(not read for this summary)'}")
        for q, m in zip(e["quotes"], e["mentions"]):
            lines.append(f'    quote: "{q}"' + (f" — mentions case findings: {'; '.join(m)}" if m else ""))
        if not e["quotes"]:
            lines.append("    (no checked quote from this passage)")
        if e["passage"]:
            lines.append(f"    full passage: {e['passage']}")
    return "\n".join(lines)


def _faith_batch(batch: list[dict]) -> dict[str, bool]:
    parts = [f"[{i + 1}] Sentence: {c['text']}\nCited:\n{evidence_text(c)}" for i, c in enumerate(batch)]
    out = invoke_json(FAITH_PROMPT, "\n\n".join(parts), FaithOut, thinking=False, timeout=e5.CONFIG["judge_timeout"],
                      model=e5.CONFIG["judge_model"], name="judge_e6_faithfulness")
    if out is None:
        return {}
    by_index = {j.index: j.supported for j in out.judgements}
    return {c["key"]: by_index[i + 1] for i, c in enumerate(batch) if i + 1 in by_index}


def judge(record: dict) -> None:
    """Fill record["faithfulness"][case][sentence key] where missing; a new judge prompt starts over."""
    if record.get("judge_version") != version(FAITH_PROMPT):
        record["faithfulness"], record["judge_version"] = {}, version(FAITH_PROMPT)
    faith = record["faithfulness"]
    jobs = []
    for case in record["cases"]:
        todo = [c for c in claims_of(case) if c["key"] not in faith.get(case["id"], {})]
        jobs += [(case["id"], todo[i:i + FAITH_BATCH]) for i in range(0, len(todo), FAITH_BATCH)]
    with ThreadPoolExecutor(4) as pool:
        for (case_id, _), labels in zip(jobs, pool.map(lambda j: _faith_batch(j[1]), jobs)):
            faith.setdefault(case_id, {}).update(labels)
    print(f"  faithfulness: {sum(len(b) for _, b in jobs)} sentences in {len(jobs)} requests", flush=True)


# ---------- scoring

def case_counts(case: dict, record: dict | None = None) -> dict:
    notes = case["notes"]
    kept = sum(len(n["quotes"]) for n in notes)
    rejected = sum(n["rejected"] for n in notes)
    ok = [n for n in notes if not n["failed"]]
    counts = {"quote_rejected_rate": (rejected, kept + rejected),
              "reader_failed_rate": (len(notes) - len(ok), len(notes)),
              "empty_reading_rate": (sum(not n["quotes"] for n in ok), len(ok))}
    if "summary" in case:
        quoted = {q["chunk_id"] for n in notes for q in n["quotes"]}
        counts["cited_outside_notes"] = sum(int(c) not in quoted for c in CHUNK.findall(case["summary"]))
        counts["restatement"] = any(p in case["summary"] for p in CONFIG["restatement"]["phrases"])
        judged = (record or {}).get("faithfulness", {}).get(case["id"], {})
        claims = claims_of(case)
        counts["faithfulness"] = (sum(judged.get(c["key"], False) for c in claims), len(claims))
        counts["unjudged"] = any(c["key"] not in judged for c in claims)
    return counts


def report(record: dict) -> dict:
    counts = [case_counts(c, record) for c in record["cases"]]
    summary = {}
    for rate in RATES:
        num, den = [c.get(rate, (0, 0))[0] for c in counts], [c.get(rate, (0, 0))[1] for c in counts]
        summary[rate] = bootstrap_ratio_ci(num, den) if sum(den) else (None, None, None)
    cases = record["cases"]
    summary |= {"readings": sum(len(c["notes"]) for c in cases),
                "reader_requests": sum(c["readers"]["requests"] for c in cases),
                "seconds_read_p50": float(np.median([c["seconds_read"] for c in cases])),
                "seconds_read_max": float(max(c["seconds_read"] for c in cases))}
    written = [c for c in cases if "summary" in c]
    if written:
        summary |= {"cited_outside_notes": sum(n.get("cited_outside_notes", 0) for n in counts),
                    "restatement": sum(n.get("restatement", False) for n in counts),
                    "seconds_write_p50": float(np.median([c["seconds_write"] for c in written])),
                    "cases_unjudged": sum(n.get("unjudged", False) for n in counts),
                    "writer_requests": {m: sum(c["writer"].get(m, {}).get("requests", 0) for c in written)
                                        for m in {m for c in written for m in c["writer"]}}}
    print(f"\nE6 {record['split']}: {len(cases)} cases · reader {record['reader_model']} prompt "
          f"{record['reader_prompt_version']} · writer prompt {record['writer_prompt_version']} · git {record['git']}")
    for rate in RATES:
        v, lo, hi = summary[rate]
        den = sum(c.get(rate, (0, 0))[1] for c in counts)
        print(f"  {rate:20} " + (f"{v:.3f} [{lo:.3f}, {hi:.3f}]" if v is not None else "—") + f"  (n = {den})")
    print(f"  readings {summary['readings']}, reader requests {summary['reader_requests']}; read time p50 "
          f"{summary['seconds_read_p50']:.1f} s, max {summary['seconds_read_max']:.1f} s")
    if written:
        print(f"  cited_outside_notes {summary['cited_outside_notes']} · restatement {summary['restatement']}/"
              f"{len(written)} · write time p50 {summary['seconds_write_p50']:.1f} s · writer requests "
              f"{summary['writer_requests']} · cases with an unjudged sentence {summary['cases_unjudged']}")
    return summary


def log_langfuse(record: dict, summary: dict, path: Path) -> None:
    """One experiment run on the E4 dataset (same cases), as E4 logs its own."""
    by_id = {c["id"]: case_counts(c, record) for c in record["cases"]}
    items = [i for i in get_client().get_dataset(LANGFUSE_DATASET).items
             if i.status != "ARCHIVED" and (i.metadata or {}).get("split") == record["split"]
             and i.input["id"] in by_id]

    def task(*, item, **kwargs):
        return by_id[item.input["id"]]

    def item_evaluator(*, output, **kwargs):
        return [Evaluation(name=r, value=output[r][0] / output[r][1]) for r in RATES if r in output and output[r][1]]

    def run_evaluator(**kwargs):
        out = []
        for r in RATES:
            if summary[r][0] is not None:
                v, lo, hi = summary[r]
                out += [Evaluation(name=r, value=v), Evaluation(name=f"{r}_ci_lo", value=lo),
                        Evaluation(name=f"{r}_ci_hi", value=hi)]
        return out + [Evaluation(name=k, value=summary[k]) for k in ("cited_outside_notes", "restatement")
                      if k in summary]

    versions = f"reader {record['reader_prompt_version']}, writer {record['writer_prompt_version']}"
    get_client().run_experiment(
        name=lr.experiment("E6"),
        run_name=lr.run_name("E6", record["split"], versions, path, record["git"]),
        description=lr.description("Post-ranking summary of each case: read, check, write; judged for "
                                   "faithfulness.", path),
        data=items, task=task, evaluators=[item_evaluator], run_evaluators=[run_evaluator], max_concurrency=16,
        metadata=lr.metadata("E6", record["split"], path, record["git"], reader=record["reader_prompt_version"],
                             writer=record["writer_prompt_version"], judge=record.get("judge_version")))
    get_client().flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("dev", "test"))
    parser.add_argument("--limit", type=int, help="only the first N cases of the split")
    parser.add_argument("--read-only", action="store_true", help="stop after the reading step (no DeepSeek)")
    parser.add_argument("--from", dest="source", type=Path, help="re-judge and report a saved run (no reading or "
                        "writing)")
    parser.add_argument("--langfuse", action="store_true", help="with --from: log to Langfuse again")
    args = parser.parse_args()
    if bool(args.split) == bool(args.source):
        parser.error("give exactly one of --split, --from")
    if args.source:
        path, record = args.source, json.loads(args.source.read_text(encoding="utf-8"))
        if record["dataset_sha256"] != hashlib.sha256(DATASET.read_bytes()).hexdigest():
            raise SystemExit("the saved run used another version of evals/e4/dataset.jsonl")
    else:
        rows = [r for r in load_rows() if r["split"] == args.split][:args.limit]
        record = {"split": args.split, "created_at": datetime.now().isoformat(timespec="seconds"), "git": git_version(),
                  "read_only": args.read_only, "reader_model": SUMMARY["reading"]["model"],
                  "reader_prompt_version": version(READ_PROMPT), "writer_prompt_version": version(SUPERVISOR_PROMPT),
                  "summary_config": SUMMARY, "dataset_sha256": hashlib.sha256(DATASET.read_bytes()).hexdigest(),
                  "cases": []}
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / f"{record['created_at'].replace(':', '')}.json"
        for n, row in enumerate(rows, 1):
            record["cases"].append(run_case(row, args.read_only))
            c = record["cases"][-1]
            print(f"  {n}/{len(rows)} {row['id']}: {len(c['notes'])} readings, read {c['seconds_read']} s"
                  + (f", write {c['seconds_write']} s" if "seconds_write" in c else ""), flush=True)
            path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")   # keep what was paid for
    written = any("summary" in c for c in record["cases"])
    if written:
        judge(record)
    record["summary"] = report(record)
    path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"saved {path}")
    if written and (args.split or args.langfuse):
        log_langfuse(record, record["summary"], path)


if __name__ == "__main__":
    main()
