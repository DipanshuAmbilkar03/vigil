"""Detector adapters.

`YoloDetector` is the real one. It is imported lazily and the `vision` extra is
optional, so the API, agent and eval suite all run on a machine without torch.

The contract is intentionally dumb: pixels in, normalised boxes out. All the
policy logic lives in `vision/events.py`, which means it is unit-testable
without a GPU.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from vigil.schemas import Detection, FrameObservations


class DetectorError(RuntimeError): ...


@runtime_checkable
class Detector(Protocol):
    name: str

    def detect(
        self,
        image: bytes | str | Path,
        *,
        camera_id: str = "cam-01",
        frame_ref: str = "frame",
        zones: dict[str, list[tuple[float, float]]] | None = None,
    ) -> FrameObservations: ...


def yolo_available() -> bool:
    try:
        import ultralytics  # noqa: F401
    except Exception:
        return False
    return True


class YoloDetector:
    name = "yolo"

    def __init__(
        self,
        model_path: str = "yolo11n.pt",
        *,
        confidence: float = 0.35,
        label_map: dict[str, str] | None = None,
    ) -> None:
        if not yolo_available():
            raise DetectorError(
                "ultralytics is not installed. Install the vision extra: uv sync --extra vision"
            )
        from ultralytics import YOLO

        self.model = YOLO(model_path)
        self.confidence = confidence
        self.label_map = label_map or {}

    def detect(
        self,
        image: bytes | str | Path,
        *,
        camera_id: str = "cam-01",
        frame_ref: str = "frame",
        zones: dict[str, list[tuple[float, float]]] | None = None,
    ) -> FrameObservations:
        import cv2
        import numpy as np

        if isinstance(image, bytes):
            array = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
            if array is None:
                raise DetectorError("could not decode image bytes")
        else:
            array = cv2.imread(str(image))
            if array is None:
                raise DetectorError(f"could not read image: {image}")
            frame_ref = frame_ref if frame_ref != "frame" else Path(image).name

        height, width = array.shape[:2]
        # ultralytics' return type is a union that includes raw Tensor and
        # iterators; the real value is a list of Results, so narrow explicitly.
        predictions = cast(Any, self.model.predict(array, conf=self.confidence, verbose=False))
        result = predictions[0]

        detections: list[Detection] = []
        names: dict[int, str] = result.names
        for box in result.boxes:
            x1, y1, x2, y2 = (float(value) for value in box.xyxy[0].tolist())
            raw_label = names[int(box.cls[0])]
            label = self.label_map.get(raw_label, raw_label).lower()
            track_id = int(box.id[0]) if box.id is not None else None
            detections.append(
                Detection(
                    label=label,
                    confidence=round(float(box.conf[0]), 4),
                    bbox=(
                        max(0.0, x1 / width),
                        max(0.0, y1 / height),
                        min(1.0, x2 / width),
                        min(1.0, y2 / height),
                    ),
                    track_id=track_id,
                )
            )

        return FrameObservations(
            camera_id=camera_id,
            frame_ref=frame_ref,
            width=width,
            height=height,
            detections=detections,
            zones=zones or {},
        )


def load_observations(source: str | Path | dict[str, Any]) -> FrameObservations:
    """Load a recorded observation payload — the offline stand-in for a detector."""
    payload = (
        json.loads(Path(source).read_text(encoding="utf-8"))
        if isinstance(source, (str, Path))
        else source
    )
    return FrameObservations.model_validate(payload)


def build_detector(settings=None) -> Detector:
    from vigil.config import get_settings

    settings = settings or get_settings()
    label_map: dict[str, str] | None = None
    if settings.yolo_label_map is not None:
        label_map = json.loads(Path(settings.yolo_label_map).read_text(encoding="utf-8"))
    return YoloDetector(
        settings.yolo_model,
        confidence=settings.detection_confidence,
        label_map=label_map,
    )


def load_zones(path: str | Path) -> dict[str, list[tuple[float, float]]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return {name: [(float(x), float(y)) for x, y in polygon] for name, polygon in payload.items()}
