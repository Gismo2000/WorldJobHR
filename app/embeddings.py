"""BGE-M3 client shared by the search and chat indexes."""

import os

import httpx


def embed(texts: list[str], *, timeout=120):
    if not texts:
        return []
    endpoint = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    payload = {
        "model": "bge-m3",
        "input": texts,
        "options": {"num_gpu": int(os.environ.get("EMBED_NUM_GPU", "0"))},
    }
    result = (
        httpx.post(f"{endpoint}/api/embed", json=payload, timeout=timeout, trust_env=False)
        .raise_for_status()
        .json()
    )
    vectors = result.get("embeddings", [])
    if len(vectors) != len(texts) or any(len(vec) != 1024 for vec in vectors):
        raise ValueError("Expected one 1024-dimensional BGE-M3 vector for each input.")
    return vectors
