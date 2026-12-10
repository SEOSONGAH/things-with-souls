"""Short-term IDs and default selection for automatically segmented objects.

Association is a deliberately modest class-matched, greedy IoU comparison of
adjacent processed frames. It does not recover identity after disappearance,
long occlusion, or large movement. Only CURRENT detections are returned; stale
masks and aiming candidates are never carried into a later frame.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Iterable


@dataclass(frozen=True)
class TrackedObject:
    track_id: int
    detection: Any


@dataclass(frozen=True)
class _PreviousBox:
    class_name: str
    bbox_xyxy: tuple[float, float, float, float]


def _valid_box(values) -> tuple[float, float, float, float] | None:
    try:
        box = tuple(float(value) for value in values)
    except (TypeError, ValueError):
        return None
    if len(box) != 4 or not all(math.isfinite(value) for value in box):
        return None
    x0, y0, x1, y1 = box
    return box if x1 > x0 and y1 > y0 else None


def bbox_iou(first, second) -> float:
    """Intersection-over-union of xyxy edge coordinates; invalid boxes give 0."""
    first, second = _valid_box(first), _valid_box(second)
    if first is None or second is None:
        return 0.0
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    area_first = (first[2] - first[0]) * (first[3] - first[1])
    area_second = (second[2] - second[0]) * (second[3] - second[1])
    return intersection / (area_first + area_second - intersection)


class ObjectTracker:
    """Give current detections short-term IDs without retaining their masks.

    Each detection must expose ``bbox_xyxy`` and ``class_name``. Invalid boxes
    are ignored. Output order follows input order. IDs increase monotonically,
    including when an object reappears after a missing processed frame.
    """
    def __init__(self, iou_threshold: float = 0.3):
        if not math.isfinite(iou_threshold) or not 0 < iou_threshold <= 1:
            raise ValueError("iou_threshold must be finite and in (0, 1]")
        self.iou_threshold = float(iou_threshold)
        self._previous: dict[int, _PreviousBox] = {}
        self._next_id = 1

    def update(self, detections: Iterable[Any]) -> list[TrackedObject]:
        current = []
        for detection in detections:
            box = _valid_box(detection.bbox_xyxy)
            if box is not None:
                current.append((detection, box, str(detection.class_name)))

        associations = []
        for index, (_, box, class_name) in enumerate(current):
            for track_id, previous in self._previous.items():
                if class_name != previous.class_name:
                    continue
                overlap = bbox_iou(box, previous.bbox_xyxy)
                if overlap >= self.iou_threshold:
                    associations.append((-overlap, track_id, index))
        associations.sort()
        assigned: dict[int, int] = {}
        used_ids = set()
        for _, track_id, index in associations:
            if index not in assigned and track_id not in used_ids:
                assigned[index] = track_id
                used_ids.add(track_id)

        output = []
        previous = {}
        for index, (detection, box, class_name) in enumerate(current):
            track_id = assigned.get(index)
            if track_id is None:
                track_id = self._next_id
                self._next_id += 1
            output.append(TrackedObject(track_id, detection))
            previous[track_id] = _PreviousBox(class_name, box)
        self._previous = previous
        return output


def choose_default(
    tracked: Iterable[TrackedObject],
    image_shape,
    eligible_ids: Iterable[int] | None = None,
    min_area_fraction: float = 0.001,
) -> TrackedObject | None:
    """Choose an eligible object near the image center, without class preference.

    ``image_shape`` is (height, width[, channels]). Pass IDs whose masks yield
    valid aiming candidates as ``eligible_ids``; an empty set means no target.
    If omitted, all current detections are considered eligible. Bounding-box
    area within the image must reach ``min_area_fraction`` of image area.
    Center distance uses image-normalized horizontal and vertical coordinates.
    Confidence, visible box area and then ID are deterministic tie breakers.

    This does not preserve a previous selection. The UI should first retain
    the selected ID if it is still current and eligible, then call this helper.
    """
    if len(image_shape) < 2:
        raise ValueError("image_shape must include height and width")
    height, width = float(image_shape[0]), float(image_shape[1])
    if not all(math.isfinite(value) and value > 0 for value in (height, width)):
        raise ValueError("Image dimensions must be finite and positive")
    if not math.isfinite(min_area_fraction) or not 0 <= min_area_fraction <= 1:
        raise ValueError("min_area_fraction must be finite and in [0, 1]")
    eligible = None if eligible_ids is None else set(eligible_ids)
    choices = []
    for item in tracked:
        if eligible is not None and item.track_id not in eligible:
            continue
        box = _valid_box(item.detection.bbox_xyxy)
        if box is None:
            continue
        x0, y0 = max(0.0, box[0]), max(0.0, box[1])
        x1, y1 = min(width, box[2]), min(height, box[3])
        area = max(0.0, x1 - x0) * max(0.0, y1 - y0)
        if area <= 0 or area < width * height * min_area_fraction:
            continue
        dx = (x0 + x1) / (2 * width) - 0.5
        dy = (y0 + y1) / (2 * height) - 0.5
        confidence = float(getattr(item.detection, "confidence", 0.0))
        if not math.isfinite(confidence):
            confidence = 0.0
        choices.append(((dx * dx + dy * dy, -confidence, -area, item.track_id), item))
    return min(choices, key=lambda pair: pair[0])[1] if choices else None
