"""Deterministic offline LLM.

This is not a mock in the testing sense — it is a real, rule-based policy
responder. It exists so the full pipeline (retrieve -> assess -> verify ->
report) runs with no API key, which keeps CI fast and lets anyone clone the
repo and see the system work.

It reads the same prompt a real model would and emits the same JSON contract.
"""

from __future__ import annotations

import json
import re
from typing import Any

_CLAUSE_RE = re.compile(r"clause_id:\s*([A-Za-z0-9._-]+)")
_TITLE_RE = re.compile(r"clause_id:\s*[A-Za-z0-9._-]+\s*\|\s*title:\s*([^\n|]+)")
_HINT_RE = re.compile(r"SEVERITY_HINT:\s*([a-z]+)")
_INVALID_RE = re.compile(r"INVALID_CITATIONS:\s*(.+)")
_SENTENCE_RE = re.compile(r"[^.!?]+[.!?]+")
_MAX_QUOTE_WORDS = 32


class FakeLLM:
    """Rule-based stand-in with the same output contract as a real model."""

    model = "fake-policy-responder"

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> str:
        clause_ids = _CLAUSE_RE.findall(prompt)
        titles = _TITLE_RE.findall(prompt)
        hint_match = _HINT_RE.search(prompt)
        hint = hint_match.group(1) if hint_match else "medium"

        invalid_match = _INVALID_RE.search(prompt)
        invalid = set(invalid_match.group(1).split(",")) if invalid_match else set()

        # On a repair attempt, prefer a clause that was not rejected.
        chosen = next((c for c in clause_ids if c.strip() not in invalid), None)
        if chosen is None and clause_ids:
            chosen = clause_ids[0]

        citations: list[dict[str, Any]] = []
        if chosen:
            idx = clause_ids.index(chosen)
            citations.append(
                {
                    "clause_id": chosen.strip(),
                    "title": titles[idx].strip() if idx < len(titles) else "",
                    "source": "policy",
                    "quote": _quote_for(chosen.strip(), prompt),
                }
            )

        payload = {
            "severity": hint,
            "rationale": (
                "Hazard matched a policy clause in the retrieved context; "
                "severity follows the site severity matrix for this hazard type."
            ),
            "required_actions": [
                "Stop the task and remove the person from the hazard.",
                "Record the corrective action against the cited clause.",
            ],
            "citations": citations,
            "confidence": 0.82 if citations else 0.35,
        }
        return json.dumps(payload)


def _quote_for(clause_id: str, prompt: str) -> str:
    """Pull a short verbatim snippet for the clause, so the verifier has real work.

    The offline responder should quote whole sentences. A cut-off quote reads
    like a bug in the console even though it is verbatim, so prefer the first
    complete sentence and only add a second when the total stays concise.
    """
    for block in prompt.split("\n---\n"):
        if f"clause_id: {clause_id}" not in block:
            continue
        match = re.search(r"text:\s*(.+)", block)
        if not match:
            return ""
        text = re.sub(r"\s+", " ", match.group(1).replace("…", "")).strip()
        quote = ""
        for sentence in _SENTENCE_RE.findall(text):
            candidate = f"{quote} {sentence.strip()}".strip()
            if quote and len(candidate.split()) > _MAX_QUOTE_WORDS:
                break
            quote = candidate
        return quote or " ".join(text.split()[:_MAX_QUOTE_WORDS])
    return ""


def parse_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model response.

    Models wrap JSON in prose or fences often enough that every caller needs
    this, so it lives next to the interface rather than being duplicated.
    """
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"no JSON object in model output: {text[:200]!r}") from None
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("model output JSON is not an object")
    return parsed
