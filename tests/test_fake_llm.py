from __future__ import annotations

import json

from vigil.llm.fake import FakeLLM, _quote_for


def _prompt(hazard: str, hint: str, candidates: list[tuple[str, str, str]]) -> str:
    blocks = [
        f"clause_id: {clause_id} | title: {title} | source: data/policies/manual.md\ntext: {text}"
        for clause_id, title, text in candidates
    ]
    return f"hazard: {hazard}\nSEVERITY_HINT: {hint}\n\nCANDIDATE CLAUSES\n" + "\n---\n".join(
        blocks
    )


def test_offline_responder_prefers_specific_clause_over_hub() -> None:
    prompt = _prompt(
        "ppe_missing_helmet",
        "high",
        [
            (
                "HCS-5.2",
                "Severity matrix",
                "High — missing head protection in an active work area. Critical — pedestrian "
                "within the operating envelope of moving plant.",
            ),
            (
                "HCS-2.2",
                "Head protection",
                "Head protection is mandatory in every controlled work area. A compliant helmet "
                "must be worn on the head with the chin strap fastened.",
            ),
        ],
    )
    payload = json.loads(FakeLLM().complete(system="", prompt=prompt))
    assert payload["citations"][0]["clause_id"] == "HCS-2.2"
    assert payload["citations"][0]["source"].endswith("manual.md")
    assert payload["severity"] == "high"
    assert "head protection" in " ".join(payload["required_actions"]).lower()


def test_offline_responder_selects_face_covering_clause_for_mask_hazard() -> None:
    prompt = _prompt(
        "ppe_missing_mask",
        "medium",
        [
            (
                "HCS-2.1",
                "Personal protective equipment — general duty",
                "Every person in a controlled work area must wear the minimum PPE set. "
                "Additional PPE, including respiratory protection, is specified by the task "
                "risk assessment.",
            ),
            (
                "HCS-2.5",
                "Face coverings and respiratory protection",
                "Where a task risk assessment identifies a dust, fume or airborne particulate "
                "hazard, every person exposed must wear a face covering or respirator. A mask "
                "must cover the nose and mouth.",
            ),
        ],
    )
    payload = json.loads(FakeLLM().complete(system="", prompt=prompt))
    assert payload["citations"][0]["clause_id"] == "HCS-2.5"
    assert "mask" in payload["citations"][0]["quote"].lower()


def test_offline_quote_stops_at_a_sentence_boundary() -> None:
    text = (
        "High-visibility clothing must cover the torso and be visible from all "
        "directions. Garments that are torn, heavily soiled or faded to the point "
        "that the reflective banding is no longer distinguishable are not "
        "compliant. A high-visibility vest worn over a closed jacket satisfies "
        "this clause only when the vest itself remains fully visible."
    )
    prompt = f"clause_id: HCS-2.3 | title: High-visibility clothing\ntext: {text}"
    quote = _quote_for("HCS-2.3", prompt)
    assert quote == (
        "High-visibility clothing must cover the torso and be visible from all directions."
    )
    assert quote in text
