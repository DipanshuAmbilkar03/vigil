from __future__ import annotations

from vigil.llm.fake import _quote_for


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
