from __future__ import annotations

import json
from pathlib import Path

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
