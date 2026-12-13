"""Gateway calls for retrieval, shared by every user: indexing (hpo_name, chunks) and query time.

    bge-m3          one 1024-d vector per text          -> embed_texts()
    qwen3-reranker  relevance of documents to a query   -> rerank() (T144)
"""

import os
from functools import lru_cache

import httpx
from openai import OpenAI


@lru_cache(maxsize=1)
def _client() -> OpenAI:
    return OpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"])


def embed_texts(texts: list[str], model: str | None = None) -> list[list[float]]:
    data = _client().embeddings.create(model=model or os.environ["EMBEDDING_MODEL"], input=texts).data
    return [d.embedding for d in data]


def rerank(query: str, documents: list[str], timeout: float) -> list[float]:
    """relevance_score of each document, in the order of `documents` (LiteLLM /rerank, Cohere-shaped answer
    `results[{index, relevance_score}]`). One retry, then raise: no silent fallback, like embed_texts."""
    body = {"model": os.environ["RERANK_MODEL"], "query": query, "documents": documents}
    headers = {"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"}
    for attempt in range(2):
        try:
            response = httpx.post(f"{os.environ['LLM_BASE_URL'].rstrip('/')}/rerank", json=body, headers=headers,
                                  timeout=timeout)
            response.raise_for_status()
            break
        except httpx.HTTPError:
            if attempt:
                raise
    scores = {r["index"]: r["relevance_score"] for r in response.json()["results"]}
    return [scores[i] for i in range(len(documents))]   # a missing index raises KeyError
