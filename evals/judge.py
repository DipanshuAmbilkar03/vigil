"""Citation faithfulness judging.

Two judges, deliberately separated:

* `VerifierJudge` — deterministic, checks that every reported quote appears
  verbatim in the cited clause. Runs in CI, costs nothing, cannot drift.
* `LLMJudge` — a rubric-based model judge, using a *different* model from the
  one that wrote the report (self-judging is biased toward agreement).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from vigil.agent.tools import quote_supported
from vigil.llm import LLMClient, parse_json_object
from vigil.schemas import IncidentReport, RetrievedChunk

RUBRIC = """Score the report's citation faithfulness from 0 to 2.

2 = every cited clause exists in the candidates and the quote appears verbatim.
1 = every cited clause exists, but a quote is paraphrased or truncated wrongly.
0 = a cited clause does not exist, or the quote is fabricated.

Return JSON: {"score": 0|1|2, "reason": "<one sentence>"}."""


@dataclass
class JudgeResult:
    score: int
    reason: str
    judge: str


class VerifierJudge:
    name = "verifier"

    def judge(self, report: IncidentReport, candidates: list[RetrievedChunk]) -> JudgeResult:
        by_clause = {chunk.clause_id: chunk for chunk in candidates}
        bad: list[str] = []
        for citation in report.citations:
            chunk = by_clause.get(citation.clause_id)
            if chunk is None:
                bad.append(f"{citation.clause_id} not retrieved")
            elif not quote_supported(citation.quote, chunk.text):
                bad.append(f"{citation.clause_id} quote unsupported")
        if bad:
            return JudgeResult(0, "; ".join(bad), self.name)
        if not report.citations:
            return JudgeResult(0, "no citations", self.name)
        return JudgeResult(2, "all citations resolve and quote verbatim", self.name)


class LLMJudge:
    def __init__(self, llm: LLMClient) -> None:
        self.llm = llm
        self.name = f"llm:{llm.model}"

    def judge(self, report: IncidentReport, candidates: list[RetrievedChunk]) -> JudgeResult:
        payload = {
            "report": {
                "severity": report.severity.value,
                "rationale": report.rationale,
                "citations": [citation.model_dump() for citation in report.citations],
            },
            "candidates": [
                {"clause_id": chunk.clause_id, "text": chunk.text[:600]} for chunk in candidates
            ],
        }
        raw = self.llm.complete(
            system=RUBRIC,
            prompt=json.dumps(payload, indent=2),
            json_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["score", "reason"],
                "properties": {
                    "score": {"type": "integer", "minimum": 0, "maximum": 2},
                    "reason": {"type": "string"},
                },
            },
        )
        parsed = parse_json_object(raw)
        return JudgeResult(
            score=max(0, min(2, int(parsed.get("score", 0)))),
            reason=str(parsed.get("reason", "")),
            judge=self.name,
        )
