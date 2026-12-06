from __future__ import annotations

import pytest

from vigil.rag.rerank import LexicalReranker, NoopReranker, build_reranker
from vigil.schemas import RetrievedChunk


def chunk(clause_id: str, title: str, text: str, score: float = 0.0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"{clause_id}#0",
        clause_id=clause_id,
        title=title,
        text=text,
        source="manual.md",
        score=score,
    )


def hub(score: float = 0.9) -> RetrievedChunk:
    """A clause that mentions every hazard — the classic hub document."""
    return chunk(
        "HCS-5.2",
        "Severity matrix",
        "High — missing head protection in an active work area, missing high-visibility "
        "clothing, or unauthorised entry into a restricted zone. Critical — a pedestrian "
        "within the operating envelope of moving plant.",
        score=score,
    )


def specific(score: float = 0.5) -> RetrievedChunk:
    return chunk(
        "HCS-2.2",
        "Head protection",
        "Head protection is mandatory in every controlled work area. A compliant helmet "
        "must be worn on the head with the chin strap fastened.",
        score=score,
    )


def test_title_match_beats_a_hub_clause_that_mentions_everything() -> None:
    ranked = LexicalReranker().rerank(
        "person without head protection helmet", [hub(), specific()], top_n=2
    )
    assert ranked[0].clause_id == "HCS-2.2"


def test_noop_reranker_keeps_prior_order() -> None:
    ranked = NoopReranker().rerank("anything", [hub(), specific()], top_n=2)
    assert ranked[0].clause_id == "HCS-5.2"


def test_exact_clause_id_boost() -> None:
    other = chunk("HCS-2.1", "General duty", "PPE must be worn.", score=0.8)
    ranked = LexicalReranker().rerank("HCS-2.2 head protection", [other, specific()], top_n=2)
    assert ranked[0].clause_id == "HCS-2.2"


def test_rerank_truncates_and_renumbers() -> None:
    ranked = LexicalReranker().rerank("head protection", [hub(), specific()], top_n=1)
    assert len(ranked) == 1
    assert ranked[0].rank == 0


def test_empty_input_is_safe() -> None:
    assert LexicalReranker().rerank("x", [], top_n=3) == []


def test_factory_rejects_unknown_reranker() -> None:
    assert isinstance(build_reranker("lexical"), LexicalReranker)
    with pytest.raises(ValueError):
        build_reranker("magic")


def test_weights_must_sum_to_one() -> None:
    with pytest.raises(ValueError):
        LexicalReranker(weight_title=0.9)
