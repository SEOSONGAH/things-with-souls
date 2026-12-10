"""RGB-only foreground extraction and image-space aiming candidates.

GrabCut needs a user-drawn rectangle and sometimes foreground/background
corrections. It is not automatic semantic recognition. Candidate locations
describe the segmented image, not a calibrated speaker axis or acoustic beam.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class TargetResult:
    mask: np.ndarray
    rect: tuple[int, int, int, int]
    contours: list[np.ndarray] = field(default_factory=list)
    holes: list[np.ndarray] = field(default_factory=list)
    candidates: dict[str, tuple[int, int]] = field(default_factory=dict)
    valid: bool = False
    status: str = "not_segmented"
    reason: str = "Draw a rectangle around one object."
    warnings: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "rect_xywh": list(self.rect),
            "candidates_uv": {key: list(value) for key, value in self.candidates.items()},
            "coordinate_frame": "RGB image pixels; u right, v down",
            "valid": self.valid, "status": self.status, "reason": self.reason,
            "warnings": list(self.warnings), "metrics": dict(self.metrics),
            "segmentation_review_required": True,
        }


def _rect_in_image(rect, shape):
    if len(rect) != 4:
        raise ValueError("rect must be (x, y, width, height)")
    x, y, w, h = (int(value) for value in rect)
    if w <= 0 or h <= 0:
        raise ValueError("Rectangle width and height must be positive")
    height, width = shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(width, x + w), min(height, y + h)
    if x1 - x0 < 4 or y1 - y0 < 4:
        raise ValueError("Rectangle must cover at least 4 x 4 image pixels")
    return x0, y0, x1 - x0, y1 - y0


def _main_component(mask, preferred=None):
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    if count <= 1:
        return np.zeros_like(mask, dtype=np.uint8), 0
    choices = list(range(1, count))
    if preferred is not None and np.any(preferred):
        overlaps = np.bincount(labels[np.asarray(preferred, dtype=bool)], minlength=count)
        choices.sort(key=lambda label: (int(overlaps[label]), int(stats[label, cv2.CC_STAT_AREA])), reverse=True)
    else:
        choices.sort(key=lambda label: int(stats[label, cv2.CC_STAT_AREA]), reverse=True)
    result = (labels == choices[0]).astype(np.uint8) * 255
    return result, count - 1


def _contours(mask):
    found, hierarchy = cv2.findContours(mask.copy(), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return [], []
    external, holes = [], []
    for contour, relation in zip(found, hierarchy[0]):
        (external if relation[3] < 0 else holes).append(contour)
    return external, holes


def _runs(row):
    values = np.r_[False, row > 0, False].astype(np.int8)
    changes = np.diff(values)
    return list(zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1) - 1))


def candidates_from_mask(mask, *, rect=None, row_fraction=0.5, edge_inset=0.15,
                         min_margin_px=3, min_area_px=80) -> TargetResult:
    """Place L/C/R on one interior scanline near the object's vertical middle.

    A handle separated from the body by a hole is not used as the left edge:
    the longest contiguous foreground run defines the comparison span. Similar
    competing runs (e.g. a ring or a U-shaped cross-section) are rejected rather
    than calling a side lobe the center. A small vertical search permits rounded
    boundaries but does not jump to a distant neck/base.
    """
    binary = np.asarray(mask)
    if binary.ndim != 2:
        raise ValueError("mask must be a 2D array")
    if not 0.05 <= float(row_fraction) <= 0.95:
        raise ValueError("row_fraction must be between 0.05 and 0.95")
    if not 0.05 <= float(edge_inset) <= 0.40:
        raise ValueError("edge_inset must be between 0.05 and 0.40")
    if not np.isfinite(min_margin_px) or min_margin_px < 1:
        raise ValueError("min_margin_px must be finite and >= 1")
    binary, component_count = _main_component((binary > 0).astype(np.uint8) * 255)
    ys, xs = np.nonzero(binary)
    frame_rect = (0, 0, binary.shape[1], binary.shape[0])
    result = TargetResult(mask=binary, rect=tuple(rect) if rect is not None else frame_rect)
    result.contours, result.holes = _contours(binary)
    result.metrics = {"area_px": int(len(xs)), "component_count": component_count,
                      "row_fraction": float(row_fraction), "edge_inset": float(edge_inset),
                      "min_margin_px": float(min_margin_px)}
    if component_count > 1:
        result.warnings.append("Multiple regions found; only the main connected region is used.")
    if len(xs) < min_area_px:
        result.status, result.reason = "too_small", "No sufficiently large object region. Adjust the rectangle or correction strokes."
        return result
    bx, by = int(xs.min()), int(ys.min())
    bw, bh = int(xs.max() - bx + 1), int(ys.max() - by + 1)
    result.metrics["object_bbox_xywh"] = [bx, by, bw, bh]
    # Padding supplies a real exterior even for masks touching image borders.
    distance = cv2.distanceTransform(np.pad(binary, 1), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)[1:-1, 1:-1]
    wanted_y = by + int(round((bh - 1) * float(row_fraction)))
    search = min(12, max(1, int(round(bh * 0.08))))
    rows = sorted(range(max(by, wanted_y - search), min(by + bh, wanted_y + search + 1)),
                  key=lambda y: (abs(y - wanted_y), y))
    last_failure = "narrow_surface"
    for y in rows:
        spans = sorted(_runs(binary[y]), key=lambda span: span[1] - span[0], reverse=True)
        if not spans:
            continue
        left, right = (int(value) for value in spans[0])
        span = right - left + 1
        if len(spans) > 1 and spans[1][1] - spans[1][0] + 1 >= span * 0.70:
            last_failure = "ambiguous_row"
            continue
        inside = np.flatnonzero((binary[y] > 0) & (distance[y] >= min_margin_px))
        inside = inside[(inside >= left) & (inside <= right)]
        if len(inside) < 3:
            continue
        midpoint = (left + right) / 2.0
        target_x = {"L": left + (span - 1) * edge_inset,
                    "C": midpoint, "R": right - (span - 1) * edge_inset}
        chosen = {key: int(inside[np.argmin(np.abs(inside - target))]) for key, target in target_x.items()}
        min_spacing = max(3, int(np.ceil(min_margin_px)))
        if not (chosen["L"] + min_spacing <= chosen["C"]
                and chosen["C"] + min_spacing <= chosen["R"]):
            continue
        result.candidates = {key: (x, int(y)) for key, x in chosen.items()}
        result.metrics.update({"requested_row_y": int(wanted_y), "selected_row_y": int(y),
                               "body_span_x": [left, right],
                               "boundary_margin_px": {key: float(distance[y, x]) for key, x in chosen.items()}})
        result.valid, result.status = True, "ok"
        result.reason = "RGB outline candidates ready; visually check the object mask before comparing sound."
        if y != wanted_y:
            result.warnings.append("Candidate row moved slightly to find a usable interior span.")
        if left == 0 or right == binary.shape[1] - 1 or by == 0 or by + bh == binary.shape[0]:
            result.warnings.append("Object region touches the image border; the silhouette may be incomplete.")
        return result
    result.status = last_failure
    result.reason = ("The middle row has competing parts or a large hole; adjust row height or the object mask."
                     if last_failure == "ambiguous_row" else
                     "Not enough interior space for three distinct candidates. Adjust the mask, inset, or view.")
    return result


class GrabCutSession:
    """User-initialized color segmentation with optional correction strokes."""
    def __init__(self, color_bgr, rect):
        image = np.asarray(color_bgr)
        if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
            raise ValueError("color_bgr must be uint8 H x W x 3")
        self.image = np.ascontiguousarray(image).copy()
        self.rect = _rect_in_image(rect, image.shape)
        self.labels = np.full(image.shape[:2], cv2.GC_BGD, dtype=np.uint8)
        x, y, w, h = self.rect
        self.labels[y:y + h, x:x + w] = cv2.GC_PR_FGD
        # GrabCut needs background samples even if the user's rectangle is full-frame.
        self.labels[[0, -1], :] = cv2.GC_BGD
        self.labels[:, [0, -1]] = cv2.GC_BGD
        self.foreground_mask = np.zeros(image.shape[:2], dtype=np.uint8)
        self.background_mask = np.zeros(image.shape[:2], dtype=np.uint8)
        self._bg_model = np.zeros((1, 65), dtype=np.float64)
        self._fg_model = np.zeros((1, 65), dtype=np.float64)
        self._initialized = False
        self._mask = np.zeros(image.shape[:2], dtype=np.uint8)
        # These describe the last segmentation, not candidate placement. Keep
        # them separately so changing row/inset cannot erase mask diagnostics.
        self._segmentation_warnings: list[str] = []
        self._segmentation_metrics: dict = {}
        self._segmentation_failure: tuple[str, str] | None = None
        self.last_result = TargetResult(self._mask.copy(), self.rect)

    def mark_stroke(self, points_uv, foreground=True, radius=4):
        if radius < 1:
            raise ValueError("Brush radius must be >= 1")
        points = np.asarray(points_uv, dtype=np.int32).reshape(-1, 2)
        if len(points) == 0:
            return
        stroke = np.zeros_like(self.labels)
        if len(points) > 1:
            cv2.polylines(stroke, [points], False, 255, thickness=int(radius) * 2 + 1)
        for point in points:
            cv2.circle(stroke, tuple(map(int, point)), int(radius), 255, -1)
        x, y, w, h = self.rect
        allowed = np.zeros_like(stroke)
        allowed[y:y + h, x:x + w] = 255
        stroke &= allowed
        stroke[[0, -1], :] = 0
        stroke[:, [0, -1]] = 0
        active = stroke > 0
        if foreground:
            self.foreground_mask[active] = 255
            self.background_mask[active] = 0
            self.labels[active] = cv2.GC_FGD
        else:
            self.background_mask[active] = 255
            self.foreground_mask[active] = 0
            self.labels[active] = cv2.GC_BGD

    def refine(self, iterations=3, *, row_fraction=0.5, edge_inset=0.15, min_margin_px=3):
        if not 1 <= int(iterations) <= 20:
            raise ValueError("iterations must be in [1, 20]")
        self._segmentation_warnings = []
        self._segmentation_metrics = {}
        self._segmentation_failure = None

        def fail(status, reason, metrics=None):
            self._mask.fill(0)
            self._initialized = False
            self._bg_model.fill(0)
            self._fg_model.fill(0)
            self._segmentation_failure = (status, reason)
            self._segmentation_metrics = dict(metrics or {})
            return self.result(row_fraction=row_fraction, edge_inset=edge_inset,
                               min_margin_px=min_margin_px)

        # Explicit marked foreground/background remains hard-constrained.
        self.labels[self.foreground_mask > 0] = cv2.GC_FGD
        self.labels[self.background_mask > 0] = cv2.GC_BGD
        foreground = (self.labels == cv2.GC_FGD) | (self.labels == cv2.GC_PR_FGD)
        background = (self.labels == cv2.GC_BGD) | (self.labels == cv2.GC_PR_BGD)
        if not np.any(foreground) or not np.any(background):
            return fail("no_samples",
                        "Need foreground and background samples. Redraw the rectangle or add correction strokes.")
        try:
            cv2.setRNGSeed(0)
            cv2.grabCut(self.image, self.labels, self.rect, self._bg_model, self._fg_model,
                        int(iterations), cv2.GC_EVAL if self._initialized else cv2.GC_INIT_WITH_MASK)
            self._initialized = True
        except cv2.error as exc:
            return fail("segmentation_failed",
                        "Color segmentation failed. Use a wider rectangle with visible background or add correction strokes.",
                        {"opencv_error": str(exc).splitlines()[0]})
        foreground = ((self.labels == cv2.GC_FGD) | (self.labels == cv2.GC_PR_FGD)).astype(np.uint8) * 255
        self._mask, count = _main_component(foreground, self.foreground_mask > 0)
        self._segmentation_metrics["grabcut_component_count"] = int(count)
        if count > 1:
            self._segmentation_warnings.append("Extra foreground components were excluded; review the selected object outline.")
        x, y, w, h = self.rect
        border = np.r_[self._mask[y, x:x + w], self._mask[y + h - 1, x:x + w],
                       self._mask[y:y + h, x], self._mask[y:y + h, x + w - 1]]
        if np.any(border):
            self._segmentation_warnings.append("Foreground touches the selection rectangle; enlarge the rectangle if the object is clipped.")
        self._segmentation_metrics["foreground_stroke_pixels"] = int(np.count_nonzero(self.foreground_mask))
        self._segmentation_metrics["background_stroke_pixels"] = int(np.count_nonzero(self.background_mask))
        return self.result(row_fraction=row_fraction, edge_inset=edge_inset, min_margin_px=min_margin_px)

    def result(self, *, row_fraction=0.5, edge_inset=0.15, min_margin_px=3):
        if self._segmentation_failure is not None:
            status, reason = self._segmentation_failure
            self.last_result = TargetResult(self._mask.copy(), self.rect, status=status, reason=reason)
        else:
            self.last_result = candidates_from_mask(self._mask, rect=self.rect, row_fraction=row_fraction,
                                                   edge_inset=edge_inset, min_margin_px=min_margin_px)
        self.last_result.metrics.update(self._segmentation_metrics)
        self.last_result.warnings.extend(self._segmentation_warnings)
        return self.last_result


def segment_object(color_bgr, rect, *, foreground_mask=None, background_mask=None,
                   iterations=5, row_fraction=0.5, edge_inset=0.15, min_margin_px=3):
    session = GrabCutSession(color_bgr, rect)
    for hint, foreground in ((foreground_mask, True), (background_mask, False)):
        if hint is None:
            continue
        hint = np.asarray(hint)
        if hint.shape != session.labels.shape:
            raise ValueError("Correction masks must match image height and width")
        x, y, w, h = session.rect
        valid = np.zeros_like(session.labels, dtype=bool)
        valid[y:y + h, x:x + w] = hint[y:y + h, x:x + w] > 0
        valid[[0, -1], :] = False
        valid[:, [0, -1]] = False
        if foreground:
            session.foreground_mask[valid] = 255
            session.labels[valid] = cv2.GC_FGD
        else:
            session.background_mask[valid] = 255
            session.foreground_mask[valid] = 0
            session.labels[valid] = cv2.GC_BGD
    return session.refine(iterations=iterations, row_fraction=row_fraction,
                          edge_inset=edge_inset, min_margin_px=min_margin_px)
