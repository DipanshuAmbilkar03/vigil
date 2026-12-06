from __future__ import annotations

from vigil.rag.bm25 import BM25, tokenize


def test_tokenize_drops_stopwords_and_keeps_clause_ids() -> None:
    tokens = tokenize("A person must wear HCS-2.2 head protection")
    assert "person" in tokens
    assert "hcs-2.2" in tokens
    assert "must" not in tokens


def test_bm25_ranks_exact_term_first() -> None:
    corpus = [
        tokenize("head protection helmet chin strap"),
        tokenize("delivery window vehicle gate"),
        tokenize("excavation restricted zone authorisation"),
    ]
    bm25 = BM25(corpus)
    scores = bm25.scores(tokenize("helmet chin strap"))
    assert scores[0] == max(scores)
    assert scores[1] == 0.0


def test_bm25_prefers_rare_terms() -> None:
    corpus = [
        tokenize("person person person person"),
        tokenize("forklift pedestrian segregation"),
    ]
    bm25 = BM25(corpus)
    scores = bm25.scores(tokenize("segregation"))
    assert scores[1] > scores[0]


def test_bm25_empty_corpus() -> None:
    bm25 = BM25([])
    assert len(bm25) == 0
    assert bm25.scores(tokenize("anything")) == []
