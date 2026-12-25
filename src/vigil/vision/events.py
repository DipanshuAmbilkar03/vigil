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
    iou,
)

#: A person shorter than this fraction of the frame is too small/far away to
#: reliably judge missing PPE from box absence alone. Explicit NO-* detector
#: boxes can still create an event for them.
MIN_PPE_JUDGE_HEIGHT = 0.12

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
MASK_LABELS = frozenset(
    {"mask", "face mask", "face_mask", "face covering", "face_covering", "respirator"}
)
NO_HELMET_LABELS = frozenset(
    {"no_helmet", "no-helmet", "no hardhat", "no-hardhat", "no_hardhat", "without helmet"}
)
NO_VEST_LABELS = frozenset(
    {
        "no_vest",
        "no-vest",
        "no safety vest",
        "no-safety vest",
        "no_safety_vest",
        "without vest",
    }
)
NO_MASK_LABELS = frozenset({"no_mask", "no-mask", "no mask", "without mask"})
VEHICLE_LABELS = frozenset(
    {
        "forklift",
        "truck",
        "excavator",
        "loader",
        "vehicle",
        "crane",
        "machinery",
        "plant",
        "telehandler",
        "dozer",
        "digger",
    }
)
CONE_LABELS = frozenset({"cone", "safety cone", "traffic cone", "safety_cone"})

RESTRICTED_ZONE_TOKENS = ("restricted", "exclusion", "hazard", "no-entry", "plant")


def _event_id(
    observations: FrameObservations, hazard: HazardType, subject: int, namespace: str = ""
) -> str:
    # Namespacing keeps per-user uploads of identical filenames from colliding
    # on the same deterministic event_id (and overwriting another user's row).
    prefix = f"{namespace}|" if namespace else ""
    key = f"{prefix}{observations.camera_id}|{observations.frame_ref}|{hazard}|{subject}"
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


def _negative_evidence(
    person: Detection,
    negatives: list[Detection],
    threshold: float,
    *,
    head: bool,
) -> tuple[bool, float, float, str]:
    """Match an explicit `NO-*` detector box to the person's head or torso.

    Negative detections are used as corroboration: they raise confidence in a
    missing-PPE event but never invent one on their own.
    """
    if not negatives:
        return False, 0.0, 0.0, ""
    boxes = [item.bbox for item in negatives]
    index, score = best_overlap(person.bbox, boxes, head=head)
    if index < 0 or score < threshold:
        return False, round(score, 4), 0.0, ""
    matched = negatives[index]
    return True, round(score, 4), matched.confidence, matched.label.lower()


def _missing_confidence(
    person: Detection, base_factor: float, confirmed: bool, neg_conf: float
) -> float:
    base = person.confidence * base_factor
    if confirmed:
        base = max(base, min(person.confidence, neg_conf))
    return round(min(1.0, base), 4)


def _dedupe_persons(persons: list[Detection]) -> list[Detection]:
    """Collapse duplicate boxes for the same person (keep the most confident).

    Detector NMS usually handles this, but tracker/ensemble outputs can
    double-box one worker, which would double-report every PPE issue.
    Original order is preserved for the survivors.
    """
    kept_idx: list[int] = []
    for idx in sorted(range(len(persons)), key=lambda i: persons[i].confidence, reverse=True):
        if all(iou(persons[idx].bbox, persons[other].bbox) < 0.6 for other in kept_idx):
            kept_idx.append(idx)
    return [persons[i] for i in sorted(kept_idx)]


def generate_events(
    observations: FrameObservations,
    *,
    ppe_iou_threshold: float = 0.30,
    proximity_threshold: float = 0.18,
    namespace: str = "",
) -> list[SafetyEvent]:
    persons = _dedupe_persons(_matches(observations.detections, PERSON_LABELS))
    helmets = _matches(observations.detections, HELMET_LABELS)
    vests = _matches(observations.detections, VEST_LABELS)
    masks = _matches(observations.detections, MASK_LABELS)
    no_helmets = _matches(observations.detections, NO_HELMET_LABELS)
    no_vests = _matches(observations.detections, NO_VEST_LABELS)
    no_masks = _matches(observations.detections, NO_MASK_LABELS)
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

        # Too small/far to judge PPE reliably from absence alone; an explicit
        # NO-* box can still create the event for such a person.
        judgeable = (person.bbox[3] - person.bbox[1]) >= MIN_PPE_JUDGE_HEIGHT

        helmet_ok, helmet_score = _has_ppe(person, helmets, ppe_iou_threshold, head=True)
        if not helmet_ok:
            negative, neg_overlap, neg_conf, neg_label = _negative_evidence(
                person, no_helmets, ppe_iou_threshold, head=True
            )
            if judgeable or negative:
                events.append(
                    SafetyEvent(
                        event_id=_event_id(
                            observations, HazardType.PPE_MISSING_HELMET, index, namespace
                        ),
                        hazard=HazardType.PPE_MISSING_HELMET,
                        camera_id=observations.camera_id,
                        frame_ref=observations.frame_ref,
                        captured_at=observations.captured_at,
                        zone=zone,
                        subject_bbox=person.bbox,
                        confidence=_missing_confidence(person, 0.9, negative, neg_conf),
                        description=f"{HAZARD_LABELS[HazardType.PPE_MISSING_HELMET]}"
                        + (f" in zone '{zone}'" if zone else ""),
                        evidence={
                            "subject_label": person.label,
                            "person_confidence": person.confidence,
                            "person_height_fraction": round(person.bbox[3] - person.bbox[1], 4),
                            "head_overlap": helmet_score,
                            "helmet_detections": len(helmets),
                            "negative_detection": neg_label or None,
                            "negative_overlap": neg_overlap,
                            "negative_confidence": neg_conf,
                        },
                    )
                )

        vest_ok, vest_score = _has_ppe(person, vests, ppe_iou_threshold, head=False)
        if not vest_ok:
            negative, neg_overlap, neg_conf, neg_label = _negative_evidence(
                person, no_vests, ppe_iou_threshold, head=False
            )
            if judgeable or negative:
                events.append(
                    SafetyEvent(
                        event_id=_event_id(
                            observations, HazardType.PPE_MISSING_VEST, index, namespace
                        ),
                        hazard=HazardType.PPE_MISSING_VEST,
                        camera_id=observations.camera_id,
                        frame_ref=observations.frame_ref,
                        captured_at=observations.captured_at,
                        zone=zone,
                        subject_bbox=person.bbox,
                        confidence=_missing_confidence(person, 0.85, negative, neg_conf),
                        description=f"{HAZARD_LABELS[HazardType.PPE_MISSING_VEST]}"
                        + (f" in zone '{zone}'" if zone else ""),
                        evidence={
                            "subject_label": person.label,
                            "person_confidence": person.confidence,
                            "person_height_fraction": round(person.bbox[3] - person.bbox[1], 4),
                            "torso_overlap": vest_score,
                            "vest_detections": len(vests),
                            "negative_detection": neg_label or None,
                            "negative_overlap": neg_overlap,
                            "negative_confidence": neg_conf,
                        },
                    )
                )

        # Face coverings are task-dependent (HCS-2.5), so absence of a Mask box
        # alone is not a finding. Require an explicit NO-Mask detector result.
        mask_ok, mask_score = _has_ppe(person, masks, ppe_iou_threshold, head=True)
        if not mask_ok:
            negative, neg_overlap, neg_conf, neg_label = _negative_evidence(
                person, no_masks, ppe_iou_threshold, head=True
            )
            if negative:
                events.append(
                    SafetyEvent(
                        event_id=_event_id(
                            observations, HazardType.PPE_MISSING_MASK, index, namespace
                        ),
                        hazard=HazardType.PPE_MISSING_MASK,
                        camera_id=observations.camera_id,
                        frame_ref=observations.frame_ref,
                        captured_at=observations.captured_at,
                        zone=zone,
                        subject_bbox=person.bbox,
                        confidence=_missing_confidence(person, 0.85, True, neg_conf),
                        description=f"{HAZARD_LABELS[HazardType.PPE_MISSING_MASK]}"
                        + (f" in zone '{zone}'" if zone else ""),
                        evidence={
                            "subject_label": person.label,
                            "person_confidence": person.confidence,
                            "face_overlap": mask_score,
                            "mask_detections": len(masks),
                            "negative_detection": neg_label or None,
                            "negative_overlap": neg_overlap,
                            "negative_confidence": neg_conf,
                        },
                    )
                )

        if zone and is_restricted_zone(zone):
            events.append(
                SafetyEvent(
                    event_id=_event_id(
                        observations, HazardType.UNAUTHORIZED_ZONE, index, namespace
                    ),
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
                        observations,
                        HazardType.PEDESTRIAN_VEHICLE_PROXIMITY,
                        person_index,
                        namespace,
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
