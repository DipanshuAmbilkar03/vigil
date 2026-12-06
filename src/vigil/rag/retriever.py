"""Hybrid retrieval: dense arm + BM25 arm, fused with Reciprocal Rank Fusion.

RRF is used instead of score normalisation because the two arms produce
scores on incomparable scales (cosine in [-1, 1], unbounded BM25).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np

from vigil.embeddings import Embedder
from vigil.rag.bm25 import BM25, tokenize
from vigil.rag.rerank import NoopReranker, Reranker
from vigil.rag.store import VectorStore
from vigil.schemas import RetrievedChunk


@dataclass
class _Bm25Index:
    version: int
    size: int
    records: list
    bm25: BM25


class HybridRetriever:
    def __init__(
        self,
        store: VectorStore,
        embedder: Embedder,
        *,
        retrieve_k: int = 12,
        final_k: int = 5,
        rrf_k: int = 60,
        reranker: Reranker | None = None,
    ) -> None:
        if final_k > retrieve_k:
            raise ValueError("final_k cannot exceed retrieve_k")
        self.store = store
        self.embedder = embedder
        self.retrieve_k = retrieve_k
        self.final_k = final_k
        self.rrf_k = rrf_k
        self.reranker = reranker or NoopReranker()
        self._index: _Bm25Index | None = None
        self._lock = threading.Lock()

    # -- index -------------------------------------------------------------
    def _bm25(self) -> _Bm25Index:
        with self._lock:
            if (
                self._index is None
                or self._index.version != self.store.version
                or self._index.size != len(self.store)
            ):
                records = self.store.records()
                corpus = [tokenize(f"{r.title} {r.text} {r.clause_id}") for r in records]
                self._index = _Bm25Index(
                    version=self.store.version,
                    size=len(records),
                    records=records,
                    bm25=BM25(corpus),
                )
            return self._index

    def invalidate(self) -> None:
        with self._lock:
            self._index = None

    # -- search ------------------------------------------------------------
    def search(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
        query = query.strip()
        if not query or len(self.store) == 0:
            return []
        final_k = min(k or self.final_k, self.retrieve_k)

        dense_hits = self.store.search(self.embedder.embed([query])[0], self.retrieve_k)
        dense_rank = {record.chunk_id: rank for rank, (record, _) in enumerate(dense_hits)}
        by_id: dict[str, RetrievedChunk] = {
            record.chunk_id: RetrievedChunk(**record.model_dump(), score=score, vector_score=score)
            for record, score in dense_hits
        }

        index = self._bm25()
        if len(index.bm25) > 0:
            bm25_scores = index.bm25.scores(tokenize(query))
            order = np.argsort(-np.asarray(bm25_scores))[: self.retrieve_k]
            for bm25_rank, idx in enumerate(order):
                score = float(bm25_scores[int(idx)])
                if score <= 0:
                    continue
                record = index.records[int(idx)]
                candidate = by_id.get(record.chunk_id) or RetrievedChunk(
                    **record.model_dump(), score=0.0
                )
                candidate.bm25_score = score
                fused = 1.0 / (self.rrf_k + dense_rank.get(record.chunk_id, self.retrieve_k + 1))
                fused += 1.0 / (self.rrf_k + bm25_rank + 1)
                candidate.score = fused
                by_id[record.chunk_id] = candidate

        fused_candidates = list(by_id.values())
        for candidate in fused_candidates:
            if candidate.bm25_score is None:
                candidate.score = 1.0 / (
                    self.rrf_k + dense_rank.get(candidate.chunk_id, self.retrieve_k + 1)
                )

        return self.reranker.rerank(query, fused_candidates, final_k)
