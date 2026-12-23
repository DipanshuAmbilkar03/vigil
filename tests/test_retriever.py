from __future__ import annotations

from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import MemoryVectorStore


def test_head_protection_query_finds_the_head_clause(retriever: HybridRetriever) -> None:
    hits = retriever.search("person without head protection hard hat helmet", k=5)
    assert hits
    assert hits[0].clause_id == "HCS-2.2"


def test_plant_segregation_query_finds_the_segregation_clause(
    retriever: HybridRetriever,
) -> None:
    hits = retriever.search("pedestrian forklift moving plant segregation", k=5)
    top = {hit.clause_id for hit in hits[:3]}
    assert "HCS-4.1" in top


def test_mask_query_finds_the_face_covering_clause(retriever: HybridRetriever) -> None:
    hits = retriever.search("face covering mask respiratory protection", k=5)
    assert hits[0].clause_id == "HCS-2.5"


def test_restricted_zone_query_finds_access_control(retriever: HybridRetriever) -> None:
    hits = retriever.search("restricted zone unauthorised entry authorisation", k=5)
    assert hits[0].clause_id in {"HCS-3.1", "HCS-3.2"}


def test_results_are_ranked_and_deduplicated(retriever: HybridRetriever) -> None:
    hits = retriever.search("high visibility vest", k=8)
    assert [hit.rank for hit in hits] == list(range(len(hits)))
    assert len({hit.chunk_id for hit in hits}) == len(hits)
    assert all(hits[i].score >= hits[i + 1].score for i in range(len(hits) - 1))


def test_empty_store_returns_nothing(embedder) -> None:
    retriever = HybridRetriever(MemoryVectorStore(path=None), embedder)
    assert retriever.search("anything") == []


def test_blank_query_returns_nothing(retriever: HybridRetriever) -> None:
    assert retriever.search("   ") == []


def test_reranker_prefers_exact_clause_id(retriever: HybridRetriever) -> None:
    hits = retriever.search("HCS-5.2 severity matrix", k=5)
    assert hits[0].clause_id == "HCS-5.2"


def test_index_invalidates_after_upsert(seeded_store, embedder) -> None:
    from vigil.rag.ingest import ingest_text

    retriever = HybridRetriever(seeded_store, embedder, retrieve_k=8, final_k=8)
    assert retriever.search("hazmat spill decontamination", k=3) != []
    ingest_text(
        "## HCS-8.1 Hazardous substances\n\nSpill kits and decontamination must be available.",
        "extra.md",
        seeded_store,
        embedder,
    )
    retriever.invalidate()
    hits = retriever.search("hazmat spill decontamination", k=3)
    assert any(hit.clause_id == "HCS-8.1" for hit in hits)


def test_each_hazard_retrieves_its_specific_clause(retriever: HybridRetriever) -> None:
    """Table-driven retrieval check, mirroring the hazards the system emits.

    This is the regression test for the "hub clause" problem: the severity
    matrix mentions every hazard on site, so it used to outrank the specific
    clause for all four hazard types.
    """
    from pathlib import Path

    from vigil.agent.tools import build_query
    from vigil.vision.detector import load_observations
    from vigil.vision.events import generate_events

    sample = Path(__file__).resolve().parents[1] / "data" / "samples" / "north-03-hazard.json"
    expected = {
        "ppe_missing_helmet": {"HCS-2.2"},
        "ppe_missing_vest": {"HCS-2.3"},
        "unauthorized_zone": {"HCS-3.1", "HCS-3.2"},
        "pedestrian_vehicle_proximity": {"HCS-4.1", "TMP-3.1"},
    }

    seen: set[str] = set()
    for event in generate_events(load_observations(sample)):
        hits = retriever.search(build_query(event), k=3)
        assert hits[0].clause_id in expected[event.hazard.value], (
            event.hazard.value,
            hits[0].clause_id,
        )
        seen.add(event.hazard.value)
    assert seen == set(expected)
