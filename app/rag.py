"""Atomic local Markdown indexing and reciprocal-rank fusion."""

from collections import Counter

import httpx
import numpy as np

from app.embeddings import embed
from app.store import DATA, conn


def passages(text, size=700):
    lines = text.strip().splitlines()
    if not lines:
        return
    heading = lines[0][:120]
    for start in range(0, len(text.strip()), size - 90):
        segment = text.strip()[start : start + size].strip()
        if segment:
            yield segment if not start else f"{heading}\n{segment}"
        if start + size >= len(text.strip()):
            break


def index_notes():
    rows = []
    for path in sorted((DATA / "notes").glob("*.md")):
        if path.is_file() and not path.is_symlink():
            rows.extend((path.name, p) for p in passages(path.read_text(encoding="utf-8-sig")))
    chunks = []
    for i in range(0, len(rows), 12):
        batch = rows[i : i + 12]
        vectors = embed([part for _, part in batch])
        chunks.extend(
            (name, part, np.asarray(vec)) for (name, part), vec in zip(batch, vectors, strict=True)
        )
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM chunks")
        if chunks:
            cur.executemany("INSERT INTO chunks(source,content,embedding) VALUES(%s,%s,%s)", chunks)
    return len(chunks)


def search_notes(query, limit=4):
    if not conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone():
        return []
    lexical = conn.execute(
        """SELECT id,source,content FROM chunks CROSS JOIN
        websearch_to_tsquery('russian',%s) q WHERE tsv @@ q
        ORDER BY ts_rank_cd(tsv,q) DESC, id LIMIT 15""",
        (query,),
    ).fetchall()
    try:
        vec = np.asarray(embed([query[:1500]], timeout=14)[0])
        semantic = conn.execute(
            "SELECT id,source,content FROM chunks ORDER BY embedding <=> %s,id LIMIT 15", (vec,)
        ).fetchall()
    except (httpx.HTTPError, ValueError):
        semantic = []
    weights = Counter()
    records = {}
    for result in (semantic, lexical):
        for rank, entry in enumerate(result, 1):
            weights[entry["id"]] += 1 / (30 + rank)
            records[entry["id"]] = entry
    return [records[key] for key, _ in weights.most_common(min(max(limit, 1), 8))]
