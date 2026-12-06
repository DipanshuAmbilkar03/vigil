"""Small, dependency-free BM25.

Hybrid retrieval needs a lexical arm; between dense embeddings and BM25 the
recall on exact clause identifiers ("HCS-4.1") is dramatically better, and
clause identifiers are exactly what gets hallucinated.
"""

from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "will",
        "with",
        "shall",
        "must",
        "may",
        "any",
        "all",
        "each",
        "other",
        "such",
        "this",
        "these",
        "those",
    ]
)


def tokenize(text: str) -> list[str]:
    tokens = _TOKEN_RE.findall(text.lower())
    return [token for token in tokens if token not in _STOPWORDS]


class BM25:
    """Okapi BM25 over an in-memory corpus."""

    def __init__(self, corpus: list[list[str]], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._corpus = corpus
        self._lengths = [len(doc) for doc in corpus]
        self._avgdl = (sum(self._lengths) / len(corpus)) if corpus else 0.0
        self._freqs = [Counter(doc) for doc in corpus]
        doc_freq: Counter[str] = Counter()
        for doc in corpus:
            doc_freq.update(set(doc))
        total = len(corpus)
        self._idf = {
            term: math.log(1.0 + (total - df + 0.5) / (df + 0.5)) for term, df in doc_freq.items()
        }

    def __len__(self) -> int:
        return len(self._corpus)

    def scores(self, query: list[str]) -> list[float]:
        if not self._corpus:
            return []
        results: list[float] = []
        for index, freqs in enumerate(self._freqs):
            length = self._lengths[index]
            score = 0.0
            for term in query:
                tf = freqs.get(term, 0)
                if tf == 0:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = tf + self.k1 * (1.0 - self.b + self.b * length / (self._avgdl or 1.0))
                score += idf * (tf * (self.k1 + 1.0)) / denom
            results.append(score)
        return results
