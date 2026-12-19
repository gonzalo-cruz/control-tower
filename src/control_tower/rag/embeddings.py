"""Deterministic 384-d lexical embeddings for offline forensic RAG.

The retriever fuses PostgreSQL BM25 (``tsvector``) with ``pgvector`` cosine
similarity (D3). Everything must stay deterministic in CI, Replay and offline
environments with zero API keys, so embeddings are computed locally with
feature hashing over word unigrams and bigrams rather than an external model.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections import Counter
from typing import Final

EMBEDDING_DIM: Final[int] = 384

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_BIGRAM_WEIGHT: Final[float] = 0.75


def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase alphanumeric terms.

    Args:
        text: Raw clause or query text.

    Returns:
        Ordered list of lowercase tokens.
    """
    return _TOKEN_RE.findall(text.lower())


def _feature_hash(feature: str) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
    index = int.from_bytes(digest[:8], "big") % EMBEDDING_DIM
    sign = 1.0 if digest[8] & 1 else -1.0
    return index, sign


def _features(text: str) -> Counter[str]:
    tokens = tokenize(text)
    features: Counter[str] = Counter(tokens)
    for left, right in itertools.pairwise(tokens):
        features[f"{left} {right}"] += 1
    return features


def embed_text(text: str) -> tuple[float, ...]:
    """Return a deterministic L2-normalized 384-d embedding for ``text``.

    Unigrams and bigrams are folded into a fixed-size vector with signed
    feature hashing; term weights grow sublinearly with frequency so long PDF
    clauses do not drown concise queries.

    Args:
        text: Text to embed.

    Returns:
        Tuple of 384 floats with unit L2 norm (or a basis vector for empty
        input so ``pgvector`` cosine distance stays finite).
    """
    vector = [0.0] * EMBEDDING_DIM
    features = _features(text)
    if not features:
        vector[0] = 1.0
        return tuple(vector)

    for feature, count in features.items():
        index, sign = _feature_hash(feature)
        weight = 1.0 + math.log(count)
        if " " in feature:
            weight *= _BIGRAM_WEIGHT
        vector[index] += sign * weight

    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return tuple(vector)
    return tuple(value / norm for value in vector)


def embedding_literal(values: tuple[float, ...]) -> str:
    """Format an embedding as a ``pgvector`` text literal.

    Args:
        values: Embedding vector values.

    Returns:
        Bracket-delimited vector literal accepted by ``%s::vector`` casts.

    Raises:
        ValueError: If the vector does not have ``EMBEDDING_DIM`` elements.
    """
    if len(values) != EMBEDDING_DIM:
        raise ValueError(
            f"Expected {EMBEDDING_DIM}-d embedding, received {len(values)}"
        )
    return "[" + ",".join(f"{value:.8f}" for value in values) + "]"


def embed_query_literal(query: str) -> str:
    """Embed a search query and format it as a ``pgvector`` literal.

    Args:
        query: Natural-language or keyword search query.

    Returns:
        ``pgvector`` literal for the deterministic query embedding.
    """
    return embedding_literal(embed_text(query))
