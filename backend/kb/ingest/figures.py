"""Figure description (figure_model), cached by image content (docs/ingestion-plan.md §6; image vectors removed, T144).

Cache key: figure_description (image sha256, model, PROMPT_VERSION).
Re-ingesting or rechunking never calls a model again for an image already seen.
The description only goes into embed_text (principle #1: never shown, never used as evidence).
"""

import hashlib
import time
from pathlib import Path

from core.llm import describe_image
from kb.ingest.config import INGEST
from kb.ingest.fetch import sha256
from kb.ingest.model import absolute

PROMPT = (Path(__file__).parent / "prompts" / "figure.md").read_text()
PROMPT_VERSION = hashlib.sha256(PROMPT.encode()).hexdigest()[:12]


def with_retries(call):
    """Embedding calls: up to len(embed_retry_waits) + 1 attempts, waiting between them (§6)."""
    waits = INGEST["embed_retry_waits"]
    for attempt in range(len(waits) + 1):
        try:
            return call()
        except Exception:
            if attempt == len(waits):
                raise
            time.sleep(waits[attempt])
    raise AssertionError("unreachable")


def describe(conn, image_path: str) -> str | None:
    """Cached figure_model description; None when every attempt failed (the chunk then embeds only context + caption)."""
    sha, model = sha256(absolute(image_path)), INGEST["figure_model"]
    row = conn.execute("SELECT description FROM figure_description WHERE image_sha256 = %s AND model = %s"
                       " AND prompt_version = %s", (sha, model, PROMPT_VERSION)).fetchone()
    if row:
        return row[0]
    text = describe_image(absolute(image_path), PROMPT, model=model, timeout=INGEST["figure_timeout"],
                          name="figure_description")
    if text:
        conn.execute("INSERT INTO figure_description (image_sha256, model, prompt_version, description)"
                     " VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING", (sha, model, PROMPT_VERSION, text))
        conn.commit()
    return text


def figure_data(conn, image_paths: list[str]) -> dict[str, str | None]:
    """{image_path: description} for the distinct image files of one document."""
    return {p: describe(conn, p) for p in dict.fromkeys(image_paths)}
