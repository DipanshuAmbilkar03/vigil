from __future__ import annotations

from vigil.vision.geometry import (
    bbox_center,
    bbox_in_polygon,
    best_overlap,
    head_region,
    iou,
    overlap_fraction,
    point_in_polygon,
)

PERSON = (0.10, 0.20, 0.30, 0.90)
HELMET_ON_HEAD = (0.14, 0.21, 0.26, 0.32)
HELMET_ELSEWHERE = (0.70, 0.70, 0.80, 0.80)


def test_iou_identical_and_disjoint() -> None:
    assert iou(PERSON, PERSON) == 1.0
    assert iou(PERSON, HELMET_ELSEWHERE) == 0.0


def test_iou_is_symmetric() -> None:
    assert iou(PERSON, HELMET_ON_HEAD) == iou(HELMET_ON_HEAD, PERSON)


def test_overlap_fraction_is_asymmetric() -> None:
    assert overlap_fraction(HELMET_ON_HEAD, PERSON) == 1.0
    assert overlap_fraction(PERSON, HELMET_ON_HEAD) < 0.1


def test_head_region_is_top_slice() -> None:
    x1, y1, x2, y2 = PERSON
    head = head_region(PERSON, 0.35)
    assert head == (x1, y1, x2, y1 + (y2 - y1) * 0.35)
    assert head[3] < y2


def test_best_overlap_finds_helmet_on_head() -> None:
    index, score = best_overlap(PERSON, [HELMET_ELSEWHERE, HELMET_ON_HEAD], head=True)
    assert index == 1
    assert score >= 0.3


def test_best_overlap_rejects_distant_helmet() -> None:
    _, score = best_overlap(PERSON, [HELMET_ELSEWHERE], head=True)
    assert score == 0.0


def test_bbox_center() -> None:
    assert bbox_center((0.0, 0.0, 1.0, 1.0)) == (0.5, 0.5)


def test_point_in_polygon_inside_outside_and_edge() -> None:
    square = [(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]
    assert point_in_polygon((0.5, 0.5), square)
    assert not point_in_polygon((0.1, 0.5), square)
    assert point_in_polygon((0.2, 0.5), square)  # on the edge counts as inside


def test_degenerate_polygon_is_not_a_zone() -> None:
    assert not point_in_polygon((0.5, 0.5), [(0.0, 0.0), (1.0, 1.0)])


def test_bbox_in_polygon_uses_centre() -> None:
    square = [(0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5)]
    assert bbox_in_polygon((0.1, 0.1, 0.2, 0.2), square)
    assert not bbox_in_polygon((0.4, 0.4, 0.9, 0.9), square)
