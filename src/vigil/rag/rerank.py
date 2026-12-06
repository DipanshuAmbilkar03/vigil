"""Rerankers.

The lexical reranker is intentionally real, not a placeholder: it scores term
coverage of the query over each candidate and gives an explicit boost to exact
clause-identifier matches. That is the single highest-value reranking signal
for regulatory text, and it is measurable in `evals/`.
"""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable

from vigil.rag.bm25 import tokenize
from vigil.schemas import RetrievedChunk

_CLAUSE_IN_QUERY = re.compile(r"\b[A-Z]{2,6}-\d+(?:\.\d+)*\b")


@runtime_checkable
class Reranker(Protocol):
    name: str

    def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_n: int
    ) -> list[RetrievedChunk]: ...


class NoopReranker:
    name = "none"

    def rerank(self, query: str, chunks: list[RetrievedChunk], top_n: int) -> list[RetrievedChunk]:
        ordered = sorted(chunks, key=lambda chunk: chunk.score, reverse=True)[:top_n]
        for rank, chunk in enumerate(ordered):
            chunk.rank = rank
        return ordered


class LexicalReranker:
    """Term-coverage reranker with clause-title and clause-id signals.

    Title coverage is weighted highest on purpose. Regulatory corpora contain
    "hub" clauses — a severity matrix mentions every hazard on site, so it wins
    on raw body similarity for almost any query. The clause *title* is the
    curated, specific signal, and it is what separates `Head protection` from
    `Severity matrix`.
    """

    name = "lexical"

    def __init__(
        self,
        *,
        weight_title: float = 0.40,
        weight_body: float = 0.30,
        weight_prior: float = 0.15,
        weight_clause: float = 0.15,
    ) -> None:
        total = weight_title + weight_body + weight_prior + weight_clause
        if abs(total - 1.0) > 1e-6:
            raise ValueError("reranker weights must sum to 1.0")
        self.weight_title = weight_title
        self.weight_body = weight_body
        self.weight_prior = weight_prior
        self.weight_clause = weight_clause

    def rerank(self, query: str, chunks: list[RetrievedChunk], top_n: int) -> list[RetrievedChunk]:
        if not chunks:
            return []
        query_terms = set(tokenize(query))
        query_clauses = {match.lower() for match in _CLAUSE_IN_QUERY.findall(query)}

        priors = [chunk.score for chunk in chunks]
        high, low = max(priors), min(priors)
        span = (high - low) or 1.0

        scored: list[RetrievedChunk] = []
        for chunk, prior in zip(chunks, priors, strict=True):
            title_terms = set(tokenize(chunk.title))
            body_terms = set(tokenize(f"{chunk.title} {chunk.text} {chunk.clause_id}"))
            title_coverage = (
                len(query_terms & title_terms) / len(title_terms) if title_terms else 0.0
            )
            body_coverage = len(query_terms & body_terms) / len(query_terms) if query_terms else 0.0
            clause_boost = 1.0 if chunk.clause_id.lower() in query_clauses else 0.0
            prior_norm = (prior - low) / span
            chunk.score = round(
                self.weight_title * title_coverage
                + self.weight_body * body_coverage
                + self.weight_prior * prior_norm
                + self.weight_clause * clause_boost,
                6,
            )
            scored.append(chunk)

        ordered = sorted(scored, key=lambda item: item.score, reverse=True)[:top_n]
        for rank, chunk in enumerate(ordered):
            chunk.rank = rank
        return ordered


def build_reranker(name: str) -> Reranker:
    if name in {"none", "noop"}:
        return NoopReranker()
    if name == "lexical":
        return LexicalReranker()
    raise ValueError(f"unknown reranker: {name}")
