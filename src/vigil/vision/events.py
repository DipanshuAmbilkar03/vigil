"""Turn raw detections into structured, deduplicated safety events.

This is where perception becomes something a policy engine can reason about.
The rules are deliberately explicit and testable — a vision model that says
"helmet" is not the same as an observation that a specific person is missing
one, and only the latter is actionable.
"""

from __future__ import annotations

import hashlib

from vigil.schemas import (
    HAZARD_LABELS,
    Detection,
    FrameObservations,
    HazardType,
    SafetyEvent,
)
from vigil.vision.geometry import (
    bbox_center,
    bbox_in_polygon,
    best_overlap,
    distance,
)

PERSON_LABELS = frozenset({"person", "worker", "pedestrian", "people"})
HELMET_LABELS = frozenset(
    {"helmet", "hardhat", "hard_hat", "hard-hat", "safety_helmet", "safety helmet", "hat"}
)
VEST_LABELS = frozenset(
    {
        "vest",
        "safety vest",
        "safety_vest",
        "hi_vis",
        "hi-vis",
        "hi vis",
        "hi_vis_vest",
        "high_visibility_vest",
        "high visibility clothing",
        "reflective vest",
    }
)
VEHICLE_LABELS = frozenset({"forklift", "truck", "excavator", "loader", "vehicle", "crane"})

RESTRICTED_ZONE_TOKENS = ("restricted", "exclusion", "hazard", "no-entry", "plant")


def _event_id(observations: FrameObservations, hazard: HazardType, subject: int) -> str:
    key = f"{observations.camera_id}|{observations.frame_ref}|{hazard}|{subject}"
    return hashlib.blake2b(key.encode(), digest_size=8).hexdigest()


def is_restricted_zone(name: str) -> bool:
    lowered = name.lower()
    return any(token in lowered for token in RESTRICTED_ZONE_TOKENS)


def _matches(detections: list[Detection], labels: frozenset[str]) -> list[Detection]:
    return [detection for detection in detections if detection.label.lower() in labels]


def _has_ppe(
    person: Detection,
    ppe: list[Detection],
    threshold: float,
    *,
    head: bool,
) -> tuple[bool, float]:
    boxes = [item.bbox for item in ppe]
    if not boxes:
        return False, 0.0
    _, score = best_overlap(person.bbox, boxes, head=head)
    return score >= threshold, round(score, 4)


def generate_events(
    observations: FrameObservations,
    *,
    ppe_iou_threshold: float = 0.30,
    proximity_threshold: float = 0.18,
) -> list[SafetyEvent]:
    persons = _matches(observations.detections, PERSON_LABELS)
    helmets = _matches(observations.detections, HELMET_LABELS)
    vests = _matches(observations.detections, VEST_LABELS)
    vehicles = _matches(observations.detections, VEHICLE_LABELS)

    events: list[SafetyEvent] = []
    for index, person in enumerate(persons):
        zone = next(
            (
                name
                for name, polygon in observations.zones.items()
                if bbox_in_polygon(person.bbox, polygon)
            ),
            None,
        )

        helmet_ok, helmet_score = _has_ppe(person, helmets, ppe_iou_threshold, head=True)
        if not helmet_ok:
            events.append(
                SafetyEvent(
                    event_id=_event_id(observations, HazardType.PPE_MISSING_HELMET, index),
                    hazard=HazardType.PPE_MISSING_HELMET,
                    camera_id=observations.camera_id,
                    frame_ref=observations.frame_ref,
                    captured_at=observations.captured_at,
                    zone=zone,
                    subject_bbox=person.bbox,
                    confidence=round(person.confidence * 0.9, 4),
                    description=f"{HAZARD_LABELS[HazardType.PPE_MISSING_HELMET]}"
                    + (f" in zone '{zone}'" if zone else ""),
                    evidence={
                        "subject_label": person.label,
                        "person_confidence": person.confidence,
                        "head_overlap": helmet_score,
                        "helmet_detections": len(helmets),
                    },
                )
            )

        vest_ok, vest_score = _has_ppe(person, vests, ppe_iou_threshold, head=False)
        if not vest_ok:
            events.append(
                SafetyEvent(
                    event_id=_event_id(observations, HazardType.PPE_MISSING_VEST, index),
                    hazard=HazardType.PPE_MISSING_VEST,
                    camera_id=observations.camera_id,
                    frame_ref=observations.frame_ref,
                    captured_at=observations.captured_at,
                    zone=zone,
                    subject_bbox=person.bbox,
                    confidence=round(person.confidence * 0.85, 4),
                    description=f"{HAZARD_LABELS[HazardType.PPE_MISSING_VEST]}"
                    + (f" in zone '{zone}'" if zone else ""),
                    evidence={
                        "subject_label": person.label,
                        "person_confidence": person.confidence,
                        "torso_overlap": vest_score,
                        "vest_detections": len(vests),
                    },
                )
            )

        if zone and is_restricted_zone(zone):
            events.append(
                SafetyEvent(
                    event_id=_event_id(observations, HazardType.UNAUTHORIZED_ZONE, index),
                    hazard=HazardType.UNAUTHORIZED_ZONE,
                    camera_id=observations.camera_id,
                    frame_ref=observations.frame_ref,
                    captured_at=observations.captured_at,
                    zone=zone,
                    subject_bbox=person.bbox,
                    confidence=person.confidence,
                    description=f"{HAZARD_LABELS[HazardType.UNAUTHORIZED_ZONE]}: '{zone}'",
                    evidence={
                        "subject_label": person.label,
                        "zone": zone,
                        "person_confidence": person.confidence,
                    },
                )
            )

    for person_index, person in enumerate(persons):
        person_center = bbox_center(person.bbox)
        for vehicle in vehicles:
            gap = distance(person_center, bbox_center(vehicle.bbox))
            if gap > proximity_threshold:
                continue
            events.append(
                SafetyEvent(
                    event_id=_event_id(
                        observations, HazardType.PEDESTRIAN_VEHICLE_PROXIMITY, person_index
                    ),
                    hazard=HazardType.PEDESTRIAN_VEHICLE_PROXIMITY,
                    camera_id=observations.camera_id,
                    frame_ref=observations.frame_ref,
                    captured_at=observations.captured_at,
                    subject_bbox=person.bbox,
                    confidence=round(min(person.confidence, vehicle.confidence), 4),
                    description=(
                        f"{HAZARD_LABELS[HazardType.PEDESTRIAN_VEHICLE_PROXIMITY]}: "
                        f"{vehicle.label} at {gap:.2f} frame-widths"
                    ),
                    evidence={
                        "vehicle_label": vehicle.label,
                        "distance": round(gap, 4),
                        "person_confidence": person.confidence,
                        "vehicle_confidence": vehicle.confidence,
                    },
                )
            )
            break  # one proximity event per person is enough

    return events
