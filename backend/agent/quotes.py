"""Check the verbatim quotes of the per-disease reading step (docs/summary-plan.md §2, §3.3; T145).

Copied and adapted from Attribute First, then Generate (Slobodkin et al., ACL 2024),
https://github.com/lovodkin93/attribute-first-then-generate, Apache-2.0:
- `normalize` is `rmv_spaces_and_punct` (few_shot_experiments/utils.py): lower case, no whitespace, no
  `string.punctuation`.
- `find_span` follows `find_substring` (same file): an exact case-insensitive match first, then a match of the
  normalized strings mapped back to character offsets of the original text.
- `check_quotes` follows `adapt_highlights_to_doc_alignments` (few_shot_experiments/subtask_specific_utils.py): a
  quote found in another document of the same set moves to that document.
Changes:
- `normalize` also applies NFC (Vietnamese and English text may come decomposed). The offsets of the normalized
  match are mapped back through an index array built while normalizing, one base character plus its combining marks
  at a time, instead of AFG's second walk over the text.
- AFG asserts and asks the model again (num_retries=5); here a quote that is not found is dropped and counted, with
  no new request: principle #8 drops what cannot be checked.
- "The same set" is the passages sent for one disease; the kept quote is the passage's own text at the found span,
  never the model's string. `finding_ids` keep only the case's findings; `score` (GraphRAG) is clamped to 0–100.
"""

import string
import unicodedata

_DROP = set(string.whitespace + string.punctuation)


def normalize(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFC", text).lower() if c not in _DROP)


def _normalized_with_offsets(text: str) -> tuple[str, list[tuple[int, int]]]:
    """normalize(text), plus for each of its characters the [start, end) of the text cluster it came from."""
    out: list[str] = []
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(text):
        j = i + 1
        while j < len(text) and unicodedata.combining(text[j]):
            j += 1
        for c in normalize(text[i:j]):
            out.append(c)
            spans.append((i, j))
        i = j
    return "".join(out), spans


def find_span(quote: str, text: str) -> tuple[int, int] | None:
    """[start, end) of `quote` in `text`: exact (case ignored), else after normalize; None when absent."""
    needle = normalize(quote)
    if not needle:
        return None
    lowered, q = text.lower(), quote.strip().lower()
    if len(lowered) == len(text) and q in lowered:   # lower() kept every offset
        start = lowered.index(q)
        return start, start + len(q)
    flat, spans = _normalized_with_offsets(text)
    at = flat.find(needle)
    if at < 0:
        return None
    return spans[at][0], spans[at + len(needle) - 1][1]


def check_quotes(out, passages: dict[int, str], findings: set[str]) -> tuple[list[dict], int]:
    """(notes, rejected) for one disease's ReadOut. `passages`: chunk_id -> the text the reader saw, in the order
    sent; `findings`: the case's finding ids. notes = [{chunk_id, quote, finding_ids, score}]."""
    notes, rejected = [], 0
    for q in out.quotes:
        order = ([q.source_id] if q.source_id in passages else []) + [c for c in passages if c != q.source_id]
        found = next(((c, span) for c in order if (span := find_span(q.quote, passages[c]))), None)
        if found is None:
            rejected += 1
            continue
        chunk_id, (start, end) = found
        notes.append({"chunk_id": chunk_id, "quote": passages[chunk_id][start:end],
                      "finding_ids": [f for f in dict.fromkeys(q.finding_ids) if f in findings],
                      "score": max(0, min(100, q.score))})
    return notes, rejected
