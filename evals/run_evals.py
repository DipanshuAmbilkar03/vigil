#!/usr/bin/env python
"""Evaluation harness.

Three independent measurements, because they fail for different reasons:

1. **Retrieval** — does the right clause reach the candidate set at all?
   Measured with and without the reranker (ablation).
2. **Grounding** — did the report cite only clauses that exist, with verbatim
   quotes?
3. **Decision quality** — severity floor violations, citation accuracy,
   human-review routing, latency.

Run: `uv run python evals/run_evals.py`
"""

from __future__ import annotations

import json
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from judge import VerifierJudge

from vigil.agent.service import ComplianceAgent
from vigil.agent.tools import build_query
from vigil.config import Settings
from vigil.embeddings import HashEmbedder
from vigil.llm.fake import FakeLLM
from vigil.policy_rules import SEVERITY_FLOOR as POLICY_SEVERITY_FLOOR
from vigil.rag.ingest import ingest_files
from vigil.rag.rerank import LexicalReranker, NoopReranker
from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import MemoryVectorStore
from vigil.schemas import HazardType, Severity
from vigil.vision.detector import load_observations
from vigil.vision.events import generate_events

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).resolve().parent / "golden_set.jsonl"
SAMPLE = ROOT / "data" / "samples" / "north-03-hazard.json"

EXPECTED_CLAUSE = {
    HazardType.PPE_MISSING_HELMET: {"HCS-2.2"},
    HazardType.PPE_MISSING_VEST: {"HCS-2.3"},
    HazardType.PPE_MISSING_MASK: {"HCS-2.5"},
    HazardType.UNAUTHORIZED_ZONE: {"HCS-3.1", "HCS-3.2"},
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: {"HCS-4.1", "TMP-3.1"},
}
SEVERITY_FLOOR = dict(POLICY_SEVERITY_FLOOR)
ORDER = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]


@dataclass
class RetrievalMetrics:
    arm: str
    cases: int
    recall_at_1: float
    recall_at_3: float
    recall_at_5: float
    mrr: float


def build_retriever(reranker_name: str) -> tuple[HybridRetriever, MemoryVectorStore]:
    store = MemoryVectorStore(path=None)
    embedder = HashEmbedder(384)
    ingest_files([ROOT / "data" / "policies"], store, embedder)
    reranker = LexicalReranker() if reranker_name == "lexical" else NoopReranker()
    return (
        HybridRetriever(store, embedder, retrieve_k=12, final_k=12, reranker=reranker),
        store,
    )


def evaluate_retrieval(arm: str, cases: list[dict]) -> RetrievalMetrics:
    retriever, _ = build_retriever(arm)
    hits = {1: 0, 3: 0, 5: 0}
    reciprocal = 0.0
    for case in cases:
        results = retriever.search(case["query"], k=5)
        ids = [chunk.clause_id for chunk in results]
        for k in hits:
            if any(expected in ids[:k] for expected in case["expected"]):
                hits[k] += 1
        for rank, clause_id in enumerate(ids, start=1):
            if clause_id in case["expected"]:
                reciprocal += 1.0 / rank
                break
    total = len(cases) or 1
    return RetrievalMetrics(
        arm=arm,
        cases=len(cases),
        recall_at_1=round(hits[1] / total, 3),
        recall_at_3=round(hits[3] / total, 3),
        recall_at_5=round(hits[5] / total, 3),
        mrr=round(reciprocal / total, 3),
    )


def evaluate_decisions() -> dict:
    settings = Settings(
        env="test",
        database_url="sqlite://",
        embedding_backend="hash",
        embedding_dim=384,
        llm_backend="fake",
        retrieve_k=12,
        final_k=12,
        reranker="lexical",
    )
    retriever, store = build_retriever("lexical")
    agent = ComplianceAgent(retriever, FakeLLM(), settings, engine="pipeline")
    judge = VerifierJudge()

    observations = load_observations(SAMPLE)
    events = generate_events(observations)
    latencies: list[int] = []
    judge_scores: list[int] = []
    citation_hits = 0
    floor_violations = 0

    for event in events:
        report = agent.analyze(event)
        latencies.append(report.latency_ms)
        candidates = retriever.search(build_query(event), k=12)
        judge_scores.append(judge.judge(report, candidates).score)
        if any(c.clause_id in EXPECTED_CLAUSE[event.hazard] for c in report.citations):
            citation_hits += 1
        floor = SEVERITY_FLOOR.get(event.hazard)
        if floor and ORDER.index(report.severity) < ORDER.index(floor):
            floor_violations += 1

    latencies.sort()
    p50 = statistics.median(latencies) if latencies else 0
    p95 = latencies[int(len(latencies) * 0.95) - 1] if latencies else 0

    return {
        "events": len(events),
        "citations": sum(len(agent.analyze(event).citations) for event in events),
        "grounding_rate": round(judge_scores.count(2) / len(judge_scores), 3)
        if judge_scores
        else 0.0,
        "citation_accuracy": round(citation_hits / len(events), 3) if events else 0.0,
        "severity_floor_violations": floor_violations,
        "needs_review_rate": round(
            sum(agent.analyze(event).needs_human_review for event in events) / len(events), 3
        )
        if events
        else 0.0,
        "latency_p50_ms": int(p50),
        "latency_p95_ms": int(p95),
        "cost_per_incident_usd": 0.0,
        "llm_backend": settings.llm_backend,
        "chunks_indexed": len(store),
    }


def main() -> int:
    cases = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line.strip()]
    if not cases:
        print("golden set is empty")
        return 1

    no_rerank = evaluate_retrieval("none", cases)
    reranked = evaluate_retrieval("lexical", cases)
    decisions = evaluate_decisions()

    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "retrieval": {"no_rerank": asdict(no_rerank), "lexical": asdict(reranked)},
        "decisions": decisions,
    }
    (Path(__file__).resolve().parent / "report.json").write_text(json.dumps(report, indent=2))

    print("\n### Retrieval\n")
    print("| arm | recall@1 | recall@3 | recall@5 | MRR |")
    print("|---|---:|---:|---:|---:|")
    for metrics in (no_rerank, reranked):
        print(
            f"| {metrics.arm} | {metrics.recall_at_1:.2f} | {metrics.recall_at_3:.2f} "
            f"| {metrics.recall_at_5:.2f} | {metrics.mrr:.2f} |"
        )

    print("\n### Decisions\n")
    print("| metric | value |")
    print("|---|---:|")
    for key, value in decisions.items():
        print(f"| {key} | {value} |")
    print(f"\nwrote {Path(__file__).resolve().parent / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
