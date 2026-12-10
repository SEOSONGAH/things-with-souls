"""Estimate a tall cup's main body without using its handle or handle hole.

This is a constrained silhouette model, not semantic part segmentation. It
assumes an upright/slightly tilted, approximately symmetric tumbler with a
visible rim and lower body. The lower body and rim establish a body axis; the
nearer side of the silhouette is mirrored about that axis to cut off unilateral
protrusions. Filled and unfilled handle holes therefore use the same body edge.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class BodyResult:
    mask: np.ndarray
    valid: bool = False
    status: str = "unresolved_body"
    reason: str = "A complete upright tumbler body is required."
    metrics: dict = field(default_factory=dict)

    def to_dict(self):
        return {"valid": self.valid, "status": self.status, "reason": self.reason,
                "metrics": self.metrics, "method": "rim_and_lower_body_symmetry",
                "visual_review_required": True, "depth_used": False,
                "assumptions": "Complete, tall, approximately symmetric tumbler; one lateral handle at most."}


def _first_run(values, length):
    runs = np.convolve(np.asarray(values, np.int32), np.ones(length, np.int32), "valid")
    hits = np.flatnonzero(runs == length)
    return int(hits[0]) if len(hits) else None


def body_from_mask(mask, color_bgr=None) -> BodyResult:
    """Return a body-only mask or an explicit invalid result; never full-mask fallback.

    ``color_bgr`` is accepted for caller compatibility but is not used. No
    guessed color threshold is needed, including for similarly colored handles.
    Pixels excluded by the input mask (including holes) are never added back.
    """
    supplied = np.asarray(mask)
    if supplied.ndim != 2 or min(supplied.shape) < 4:
        raise ValueError("mask must be a nonempty 2D image")
    binary = (np.isfinite(supplied) & (supplied > 0)).astype(np.uint8)
    result = BodyResult(np.zeros(binary.shape, np.uint8))

    def fail(status, reason):
        result.status, result.reason = status, reason
        return result

    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
    if count <= 1:
        return fail("empty_mask", "No recognized object mask.")
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    if stats[largest, cv2.CC_STAT_AREA] < 100:
        return fail("small_body", "Object is too small to estimate a separate body.")
    binary = (labels == largest).astype(np.uint8)
    ys, xs = np.nonzero(binary)
    top, bottom = int(ys.min()), int(ys.max())
    height = bottom - top + 1
    result.metrics.update(input_area_px=int(binary.sum()), component_count=count - 1,
                          object_bbox_xywh=[int(xs.min()), top, int(xs.max()-xs.min()+1), height])
    if np.any(binary[[0, -1], :]) or np.any(binary[:, [0, -1]]):
        return fail("clipped_body", "Show the entire tumbler, including its rim and base, inside the image.")
    if height < 32:
        return fail("small_body", "Body needs at least 32 pixels of visible height.")
    rows = np.arange(top, bottom + 1)
    present = binary[rows].any(axis=1)
    left = np.argmax(binary[rows], axis=1).astype(float)
    right = binary.shape[1] - 1 - np.argmax(binary[rows, ::-1], axis=1).astype(float)
    widths = right - left + 1
    centers = (left + right) / 2
    # The lower straight section is below the usual handle attachments. Exclude
    # the rounded bottom itself, which carries little axis information.
    lower = (rows >= top + height * .74) & (rows <= top + height * .94) & present
    if lower.sum() < 6:
        return fail("no_lower_body", "Not enough visible lower-body rows.")
    base_width = float(np.median(widths[lower]))
    if base_width < 12 or height / base_width < 1.25:
        return fail("not_tall_tumbler", "This silhouette is too short or narrow for the tall-tumbler body model.")
    lower_y = float(np.median(rows[lower]))
    lower_x = float(np.median(centers[lower]))
    lower_slope, lower_offset = np.polyfit(rows[lower], centers[lower], 1)
    lower_residual = float(np.percentile(np.abs(centers[lower] - (lower_slope*rows[lower]+lower_offset)), 90))
    result.metrics.update(lower_body_width_px=base_width, lower_axis_residual_px=lower_residual)
    if lower_residual > max(2.5, base_width * .055):
        return fail("unstable_lower_body", "Lower body is occluded or irregular; a reliable body axis was not found.")
    # Ignore thin straws and lid knobs. The first sustained wide rows constitute
    # a rim anchor, before a typical side handle widens the silhouette.
    run_length = max(3, min(7, round(height * .025)))
    wide = present & (widths >= base_width * .65)
    start = _first_run(wide, run_length)
    if start is None or start > height * .30:
        return fail("no_rim", "A sufficiently wide upper rim was not found.")
    rim_rows = np.arange(start, min(height, start + run_length))
    rim_x = float(np.median(centers[rim_rows]))
    rim_y = float(np.median(rows[rim_rows]))
    if lower_y - rim_y < 20:
        return fail("no_axis", "Rim and lower body are too close to define an axis.")
    slope = (lower_x - rim_x) / (lower_y - rim_y)
    offset = rim_x - slope * rim_y
    anchor_error = float(abs(rim_x - (lower_slope*rim_y+lower_offset)))
    result.metrics.update(rim_anchor_uv=[rim_x, rim_y], lower_anchor_uv=[lower_x, lower_y],
                          axis_slope_dx_dy=float(slope), axis_offset_x=float(offset),
                          rim_lower_axis_difference_px=anchor_error,
                          tilt_degrees=float(np.degrees(np.arctan(slope))))
    if abs(slope) > .45:
        return fail("strong_tilt", "Keep the tumbler within about 24 degrees of upright for body estimation.")
    # A handle reaching the rim can bias the top anchor itself. Keep this
    # agreement tolerance below the smallest supported edge inset rather than
    # accepting a shifted axis that can mirror a handle back into the body.
    if anchor_error > max(2.0, base_width * .05):
        return fail("ambiguous_rim_axis", "Rim and lower body disagree; handle, occlusion or shape makes the body ambiguous.")
    axis = slope * rows + offset
    dl, dr = axis - left, right - axis
    body_rows = (rows >= rows[start]) & present
    central = body_rows & (rows >= rows[start] + (bottom-rows[start])*.15) & (rows <= rows[start] + (bottom-rows[start])*.70)
    # The axis must pass through visible material. A ring or U-shape must not
    # turn into a fabricated solid body simply because it is symmetric.
    axis_pixels = np.clip(np.rint(axis).astype(int), 0, binary.shape[1]-1)
    axis_coverage = float(np.mean(binary[rows[central], axis_pixels[central]])) if central.any() else 0.0
    result.metrics["axis_foreground_fraction"] = axis_coverage
    if axis_coverage < .90:
        return fail("hollow_or_occluded_body", "The estimated body axis crosses a large hole or occlusion.")
    radius = np.minimum(dl, dr)
    if np.median(radius[central]) < 6:
        return fail("narrow_body", "Not enough continuous main-body surface.")
    body_width = 2 * radius + 1
    if np.percentile(body_width[central], 75) > base_width * 1.65:
        return fail("bilateral_or_flared_shape", "Both sides widen too much to separate a handle from the body reliably.")
    excess = dr - dl
    threshold = max(5.0, base_width * .13)
    left_excess = int(np.count_nonzero(central & (excess < -threshold)))
    right_excess = int(np.count_nonzero(central & (excess > threshold)))
    if min(left_excess, right_excess) > max(4, height * .10):
        return fail("competing_protrusions", "Protrusions on both sides make the main body ambiguous.")
    output = np.zeros_like(binary)
    for index in np.flatnonzero(body_rows):
        lo, hi = int(np.ceil(axis[index]-radius[index])), int(np.floor(axis[index]+radius[index]))
        if lo <= hi:
            output[rows[index], lo:hi+1] = binary[rows[index], lo:hi+1]
    # Disconnected artifacts are not eligible surfaces; retain the largest body.
    n, comps, component_stats, _ = cv2.connectedComponentsWithStats(output, 8)
    if n <= 1:
        return fail("empty_body", "No continuous body remained after excluding side protrusions.")
    chosen = 1 + int(np.argmax(component_stats[1:, cv2.CC_STAT_AREA]))
    output = (comps == chosen).astype(np.uint8) * 255
    body_area = int(np.count_nonzero(output))
    if body_area < 100 or body_area < .40 * binary.sum():
        return fail("implausible_body", "Too little main body remains; show the entire unobscured tumbler.")
    result.mask, result.valid, result.status = output, True, "body_estimated"
    result.reason = "Body estimated from rim and lower-body axis; side handle excluded. Check the body outline."
    result.metrics.update(body_area_px=body_area, excluded_area_px=int(binary.sum())-body_area,
                          handle_side=("left" if left_excess > right_excess and left_excess > height*.08 else
                                       "right" if right_excess > left_excess and right_excess > height*.08 else "none_or_unresolved"),
                          left_protrusion_rows=left_excess, right_protrusion_rows=right_excess,
                          source_holes_preserved=True, body_edge_estimated=True,
                          algorithm="rim/lower-body axis + nearest-side reflection")
    return result
