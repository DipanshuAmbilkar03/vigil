from __future__ import annotations

import json
from pathlib import Path

import pytest

from vigil.schemas import FrameObservations, HazardType
from vigil.vision.detector import load_observations
from vigil.vision.events import generate_events, is_restricted_zone

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "samples" / "north-03-hazard.json"


def _frame(detections: list[dict], zones: dict | None = None) -> FrameObservations:
    return FrameObservations.model_validate(
        {
            "camera_id": "cam-test",
            "frame_ref": "frame.jpg",
            "captured_at": "2026-11-18T09:14:22Z",
            "detections": detections,
            "zones": zones or {},
        }
    )


def test_sample_frame_produces_expected_hazards() -> None:
    events = generate_events(load_observations(SAMPLE))
    hazards = [event.hazard for event in events]

    assert hazards.count(HazardType.PPE_MISSING_HELMET) == 1
    assert hazards.count(HazardType.PPE_MISSING_VEST) == 1
    assert hazards.count(HazardType.UNAUTHORIZED_ZONE) == 1
    assert hazards.count(HazardType.PEDESTRIAN_VEHICLE_PROXIMITY) == 1
    assert len(events) == 4


def test_helmet_on_head_suppresses_false_positive() -> None:
    frame = _frame(
        [
            {"label": "person", "confidence": 0.95, "bbox": [0.4, 0.3, 0.55, 0.85]},
            {"label": "helmet", "confidence": 0.9, "bbox": [0.43, 0.31, 0.52, 0.42]},
        ]
    )
    hazards = [event.hazard for event in generate_events(frame)]
    assert HazardType.PPE_MISSING_HELMET not in hazards


def test_helmet_in_a_different_place_does_not_count() -> None:
    frame = _frame(
        [
            {"label": "person", "confidence": 0.95, "bbox": [0.1, 0.1, 0.2, 0.6]},
            {"label": "helmet", "confidence": 0.9, "bbox": [0.7, 0.1, 0.8, 0.2]},
        ]
    )
    hazards = [event.hazard for event in generate_events(frame)]
    assert HazardType.PPE_MISSING_HELMET in hazards


def test_restricted_zone_event_only_for_restricted_names() -> None:
    square = [[0.0, 0.0], [0.6, 0.0], [0.6, 0.6], [0.0, 0.6]]
    person = [{"label": "person", "confidence": 0.9, "bbox": [0.1, 0.1, 0.2, 0.4]}]

    open_zone = _frame(person, {"walkway": square})
    assert HazardType.UNAUTHORIZED_ZONE not in [
        event.hazard for event in generate_events(open_zone)
    ]

    restricted = _frame(person, {"excavation-restricted": square})
    assert HazardType.UNAUTHORIZED_ZONE in [event.hazard for event in generate_events(restricted)]


def test_is_restricted_zone() -> None:
    assert is_restricted_zone("excavation-restricted")
    assert is_restricted_zone("Plant Envelope")
    assert not is_restricted_zone("pedestrian-walkway")


def test_event_ids_are_stable_and_frame_specific() -> None:
    first = generate_events(load_observations(SAMPLE))
    second = generate_events(load_observations(SAMPLE))
    assert [event.event_id for event in first] == [event.event_id for event in second]
    assert len({event.event_id for event in first}) == len(first)


def test_proximity_requires_distance_threshold() -> None:
    far = _frame(
        [
            {"label": "person", "confidence": 0.9, "bbox": [0.05, 0.1, 0.15, 0.5]},
            {"label": "forklift", "confidence": 0.9, "bbox": [0.80, 0.1, 0.95, 0.5]},
        ]
    )
    assert HazardType.PEDESTRIAN_VEHICLE_PROXIMITY not in [
        event.hazard for event in generate_events(far)
    ]


def test_observations_round_trip_json() -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    frame = FrameObservations.model_validate(payload)
    assert frame.zones["excavation-restricted"][0] == (0.0, 0.2)
    assert len(frame.detections) == 5


def test_label_aliases_from_finetuned_datasets() -> None:
    """Datasets call them hardhat, hard-hat, safety vest... map them all."""
    frame = _frame(
        [
            {"label": "person", "confidence": 0.95, "bbox": [0.40, 0.30, 0.55, 0.85]},
            {"label": "hard-hat", "confidence": 0.90, "bbox": [0.43, 0.31, 0.52, 0.42]},
            {"label": "safety vest", "confidence": 0.85, "bbox": [0.42, 0.50, 0.53, 0.68]},
        ]
    )
    hazards = [event.hazard for event in generate_events(frame)]
    assert HazardType.PPE_MISSING_HELMET not in hazards
    assert HazardType.PPE_MISSING_VEST not in hazards


def test_hat_alone_counts_as_head_protection() -> None:
    frame = _frame(
        [
            {"label": "person", "confidence": 0.9, "bbox": [0.4, 0.3, 0.55, 0.85]},
            {"label": "hat", "confidence": 0.9, "bbox": [0.43, 0.31, 0.52, 0.42]},
        ]
    )
    assert HazardType.PPE_MISSING_HELMET not in [event.hazard for event in generate_events(frame)]


def test_label_map_covers_all_ten_model_classes() -> None:
    path = Path(__file__).resolve().parents[1] / "models" / "label_map.json"
    if not path.exists():
        pytest.skip("model artifacts are not committed; fetch the release artifacts first")
    mapping = json.loads(path.read_text(encoding="utf-8"))
    assert set(mapping) == {
        "Hardhat",
        "Mask",
        "NO-Hardhat",
        "NO-Mask",
        "NO-Safety Vest",
        "Person",
        "Safety Cone",
        "Safety Vest",
        "machinery",
        "vehicle",
    }
    assert mapping["NO-Hardhat"] == "no_helmet"
    assert mapping["NO-Safety Vest"] == "no_vest"
    assert mapping["NO-Mask"] == "no_mask"
    assert mapping["Mask"] == "mask"
    assert mapping["machinery"] == "machinery"
    assert mapping["Safety Cone"] == "cone"


def _covered_person(**extra: object) -> FrameObservations:
    detections = [
        {"label": "person", "confidence": 0.9, "bbox": [0.4, 0.3, 0.55, 0.85]},
        {"label": "helmet", "confidence": 0.9, "bbox": [0.43, 0.31, 0.52, 0.42]},
        {"label": "vest", "confidence": 0.88, "bbox": [0.42, 0.50, 0.53, 0.68]},
    ]
    detections.extend(extra.get("detections", []))
    return _frame(detections)


def test_negative_mask_detection_creates_mask_event() -> None:
    frame = _covered_person(
        detections=[
            {"label": "no_mask", "confidence": 0.77, "bbox": [0.44, 0.34, 0.50, 0.41]},
        ]
    )
    events = generate_events(frame)
    assert [event.hazard for event in events] == [HazardType.PPE_MISSING_MASK]
    event = events[0]
    assert event.evidence["negative_detection"] == "no_mask"
    assert event.confidence >= 0.77


def test_absence_of_mask_alone_is_not_flagged() -> None:
    events = generate_events(_covered_person())
    assert HazardType.PPE_MISSING_MASK not in [event.hazard for event in events]


def test_positive_mask_suppresses_mask_event() -> None:
    frame = _covered_person(
        detections=[
            {"label": "mask", "confidence": 0.86, "bbox": [0.44, 0.34, 0.50, 0.41]},
            {"label": "no_mask", "confidence": 0.61, "bbox": [0.44, 0.34, 0.50, 0.41]},
        ]
    )
    assert HazardType.PPE_MISSING_MASK not in [event.hazard for event in generate_events(frame)]


def test_negative_detection_boosts_missing_ppe_confidence() -> None:
    person_only = _frame([{"label": "person", "confidence": 0.80, "bbox": [0.1, 0.1, 0.3, 0.7]}])
    baseline = next(
        event
        for event in generate_events(person_only)
        if event.hazard is HazardType.PPE_MISSING_HELMET
    )
    confirmed = _frame(
        [
            {"label": "person", "confidence": 0.80, "bbox": [0.1, 0.1, 0.3, 0.7]},
            {"label": "no_helmet", "confidence": 0.91, "bbox": [0.13, 0.12, 0.24, 0.28]},
        ]
    )
    boosted = next(
        event
        for event in generate_events(confirmed)
        if event.hazard is HazardType.PPE_MISSING_HELMET
    )
    assert baseline.confidence == 0.72
    assert boosted.confidence == 0.80
    assert boosted.evidence["negative_detection"] == "no_helmet"


def test_tiny_person_is_not_judged_for_missing_ppe() -> None:
    # A distant person (height 5% of frame) with no PPE boxes and no explicit
    # NO-* detection: too small to judge, so no PPE events — but presence in
    # a restricted zone is still an event.
    frame = _frame(
        [{"label": "person", "confidence": 0.9, "bbox": [0.4, 0.5, 0.45, 0.55]}],
        zones={"restricted-yard": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]},
    )
    hazards = [event.hazard for event in generate_events(frame)]
    assert HazardType.PPE_MISSING_HELMET not in hazards
    assert HazardType.PPE_MISSING_VEST not in hazards
    assert HazardType.UNAUTHORIZED_ZONE in hazards


def test_tiny_person_with_negative_detection_still_flagged() -> None:
    frame = _frame(
        [
            {"label": "person", "confidence": 0.9, "bbox": [0.4, 0.5, 0.45, 0.55]},
            {"label": "no_helmet", "confidence": 0.85, "bbox": [0.41, 0.5, 0.44, 0.53]},
        ]
    )
    hazards = [event.hazard for event in generate_events(frame)]
    assert HazardType.PPE_MISSING_HELMET in hazards


def test_duplicate_person_boxes_are_deduped() -> None:
    frame = _frame(
        [
            {"label": "person", "confidence": 0.7, "bbox": [0.1, 0.1, 0.3, 0.7]},
            {"label": "person", "confidence": 0.95, "bbox": [0.11, 0.11, 0.3, 0.7]},
        ]
    )
    events = generate_events(frame)
    helmet_events = [e for e in events if e.hazard is HazardType.PPE_MISSING_HELMET]
    assert len(helmet_events) == 1
    assert helmet_events[0].confidence == pytest.approx(0.95 * 0.9)


def test_machinery_counts_as_moving_plant_for_proximity() -> None:
    frame = _frame(
        [
            {"label": "person", "confidence": 0.9, "bbox": [0.30, 0.30, 0.40, 0.75]},
            {"label": "machinery", "confidence": 0.88, "bbox": [0.42, 0.35, 0.62, 0.70]},
        ]
    )
    proximity = [
        event
        for event in generate_events(frame)
        if event.hazard is HazardType.PEDESTRIAN_VEHICLE_PROXIMITY
    ]
    assert len(proximity) == 1
    assert "machinery" in proximity[0].description
    assert proximity[0].evidence["vehicle_label"] == "machinery"
