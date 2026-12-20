"""Embedding service with pluggable backends.

Local default: deterministic hashing vectorizer (bag-of-words hashed into a
fixed-dim space, l2-normalized). Zero network, zero model download, stable
across runs — good enough to demonstrate hybrid retrieval mechanics and to
measure retrieval quality on the eval set. The interface accepts an
OpenAI-compatible embedding endpoint for production (compose/real env).
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import numpy as np

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class EmbeddingBackend(Protocol):
    dim: int

    async def embed(self, text: str) -> list[float]: ...


class HashingVectorizer:
    """Deterministic feature hashing. Captures unigrams + bigrams."""

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        tokens = _TOKEN_RE.findall(text.lower())
        feats = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]
        v = np.zeros(self.dim, dtype=np.float32)
        for f in feats:
            h = int.from_bytes(hashlib.md5(f.encode()).digest()[:8], "little")
            idx = h % self.dim
            sign = 1.0 if (h >> 63) & 1 == 0 else -1.0
            v[idx] += sign
        n = np.linalg.norm(v)
        return (v / n if n > 0 else v).tolist()

    async def embed(self, text: str) -> list[float]:
        return self._vec(text)


class OpenAIEmbeddingBackend:
    """OpenAI-compatible embeddings endpoint (production path)."""

    def __init__(self, api_key: str, model: str = "text-embedding-3-small",
                 dim: int = 1536, base_url: str | None = None) -> None:
        from openai import AsyncOpenAI  # lazy

        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model
        self.dim = dim

    async def embed(self, text: str) -> list[float]:
        resp = await self.client.embeddings.create(model=self.model, input=text[:6000])
        return resp.data[0].embedding


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)
