"""Hybrid retrieval: keyword (BM25-ish) + vector cosine -> Reciprocal Rank
Fusion -> optional rerank -> tenant/role filtered, current-version aware.

Naive RAG (pure vector top-k, no fusion) is exposed separately for the
baseline comparison in the evaluation report.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from sqlalchemy import select

from resolveops.db.base import RetrievedChunk, ensure_utc, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.rag.embeddings import HashingVectorizer, cosine

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass
class RetrievalHit:
    chunk_id: str
    document_id: str
    policy_key: str
    version: int
    heading: str
    content: str
    score: float
    citation: str
    superseded: bool


def _bm25_scores(query: str, chunks: list[RetrievedChunk], k1: float = 1.4, b: float = 0.75) -> list[float]:
    """Lightweight BM25 over the candidate set."""
    q_terms = _TOKEN_RE.findall(query.lower())
    docs = [_TOKEN_RE.findall(c.content.lower()) for c in chunks]
    avgdl = sum(len(d) for d in docs) / max(1, len(docs))
    n_docs = len(docs)
    scores = []
    for d in docs:
        score = 0.0
        tf: dict[str, int] = {}
        for t in d:
            tf[t] = tf.get(t, 0) + 1
        for qt in q_terms:
            f = tf.get(qt, 0)
            if f == 0:
                continue
            df = sum(1 for dd in docs if qt in dd)
            idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            score += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * len(d) / max(1, avgdl)))
        scores.append(score)
    return scores


def _rrf(rankings: list[list[str]], k: int = 60) -> dict[str, float]:
    """Reciprocal Rank Fusion over chunk-id rankings."""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, cid in enumerate(ranking):
            fused[cid] = fused.get(cid, 0.0) + 1.0 / (k + rank + 1)
    return fused


def _is_superseded(policy_key: str, version: int, key_versions: dict[str, set[int]]) -> bool:
    return version < max(key_versions.get(policy_key, {version}))


class HybridRetriever:
    def __init__(self, backend=None, dim: int = 512) -> None:
        self.backend = backend or HashingVectorizer(dim=dim)

    async def retrieve(
        self,
        tenant_id: str,
        role: str,
        query: str,
        top_k: int = 5,
        mode: str = "hybrid",  # hybrid | vector | keyword
        rerank: bool = True,
        policy_key: str | None = None,
    ) -> list[RetrievalHit]:
        # load tenant-visible candidate chunks
        async with get_sessionmaker()() as session:
            q = select(RetrievedChunk).where(RetrievedChunk.tenant_id == tenant_id)
            if policy_key:
                q = q.where(RetrievedChunk.policy_key == policy_key)
            rows = (await session.execute(q)).scalars().all()

        if not rows:
            return []

        # role filtering + current-version awareness
        versions: dict[str, set[int]] = {}
        for r in rows:
            versions.setdefault(r.policy_key, set()).add(r.version)
        now = utcnow()
        candidates = [
            r for r in rows
            if (not r.restricted_roles or role in r.restricted_roles)
        ]

        if not candidates:
            return []

        # --- candidate scoring -------------------------------------------
        kw = _bm25_scores(query, candidates)
        q_emb = await self.backend.embed(query)
        vec_scores = [cosine(q_emb, r.embedding) for r in candidates]

        if mode == "vector":
            order = sorted(range(len(candidates)), key=lambda i: -vec_scores[i])
        elif mode == "keyword":
            order = sorted(range(len(candidates)), key=lambda i: -kw[i])
        else:  # hybrid via Reciprocal Rank Fusion
            kw_rank = sorted(range(len(candidates)), key=lambda i: -kw[i])
            vec_rank = sorted(range(len(candidates)), key=lambda i: -vec_scores[i])
            fused = _rrf([[candidates[i].id for i in kw_rank],
                          [candidates[i].id for i in vec_rank]])
            order = sorted(range(len(candidates)),
                           key=lambda i: -fused.get(candidates[i].id, 0.0))

        # optional lexical rerank: boost by heading + query term overlap
        if rerank:
            q_terms = set(_TOKEN_RE.findall(query.lower()))

            def rerank_score(i: int) -> float:
                c = candidates[i]
                text_terms = set(_TOKEN_RE.findall((c.heading + " " + c.content).lower()))
                overlap = len(q_terms & text_terms) / max(1, len(q_terms))
                return order.index(i) - (1.0 - overlap)  # stable sort, boost overlap

            order = sorted(order, key=rerank_score)

        hits = []
        for idx in order[:top_k]:
            c = candidates[idx]
            superseded = c.version < max(versions.get(c.policy_key, {c.version}))
            hits.append(RetrievalHit(
                chunk_id=c.id, document_id=c.document_id, policy_key=c.policy_key,
                version=c.version, heading=c.heading, content=c.content,
                score=float(max(vec_scores[idx], kw[idx])), superseded=superseded,
                citation=f"{c.policy_key} v{c.version}",
            ))
        return hits
