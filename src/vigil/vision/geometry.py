"""Bounding-box and polygon geometry, in normalised image coordinates.

Pure Python on purpose: no shapely, no numpy required, trivially testable.
Coordinates are (x1, y1, x2, y2) with x1 <= x2 and y1 <= y2 in 0..1 space.
"""

from __future__ import annotations

from vigil.schemas import BBox, Point, Polygon


def area(box: BBox) -> float:
    x1, y1, x2, y2 = box
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def intersection(a: BBox, b: BBox) -> float:
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def iou(a: BBox, b: BBox) -> float:
    inter = intersection(a, b)
    union = area(a) + area(b) - inter
    return inter / union if union > 0 else 0.0


def overlap_fraction(inner: BBox, outer: BBox) -> float:
    """Fraction of `inner` covered by `outer` — asymmetric, unlike IoU."""
    inner_area = area(inner)
    return intersection(inner, outer) / inner_area if inner_area > 0 else 0.0


def bbox_center(box: BBox) -> Point:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def head_region(box: BBox, ratio: float = 0.35) -> BBox:
    """Top slice of a person box, where a helmet would be.

    Helmets overlap the head, not the whole body, so matching against the full
    person box with IoU fails badly. This is the fix.
    """
    x1, y1, x2, y2 = box
    return (x1, y1, x2, y1 + (y2 - y1) * ratio)


def point_in_polygon(point: Point, polygon: Polygon) -> bool:
    """Ray casting. Points exactly on an edge are considered inside."""
    if len(polygon) < 3:
        return False
    x, y = point
    inside = False
    j = len(polygon) - 1
    for i, (xi, yi) in enumerate(polygon):
        xj, yj = polygon[j]
        if _on_segment((x, y), (xi, yi), (xj, yj)):
            return True
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def _on_segment(point: Point, a: Point, b: Point, eps: float = 1e-9) -> bool:
    (px, py), (ax, ay), (bx, by) = point, a, b
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    if abs(cross) > eps:
        return False
    return (
        min(ax, bx) - eps <= px <= max(ax, bx) + eps
        and min(ay, by) - eps <= py <= max(ay, by) + eps
    )


def bbox_in_polygon(box: BBox, polygon: Polygon) -> bool:
    return point_in_polygon(bbox_center(box), polygon)


def distance(a: Point, b: Point) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def best_overlap(
    reference: BBox, candidates: list[BBox], *, head: bool = False
) -> tuple[int, float]:
    """Return (index, score) of the candidate that best covers `reference`.

    Score is the max of IoU and containment fraction, evaluated against the
    head region when `head=True`.
    """
    target = head_region(reference) if head else reference
    best_index, best_score = -1, 0.0
    for index, candidate in enumerate(candidates):
        score = max(iou(target, candidate), overlap_fraction(candidate, target))
        if score > best_score:
            best_index, best_score = index, score
    return best_index, best_score
