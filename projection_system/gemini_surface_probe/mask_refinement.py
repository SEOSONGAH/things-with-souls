"""Conservative automatic RGB refinement of enclosed holes in instance masks.

This does not establish physical holes: similar-colored paint, transparent
surfaces, shadows and missing color contrast can still mislead GrabCut. The
model's exterior silhouette is preserved; only enclosed background components
are eligible for removal. Raw masks should be retained alongside the result.
"""
from __future__ import annotations

from time import perf_counter

import cv2
import numpy as np


def refine_mask(color_bgr, mask) -> tuple[np.ndarray, dict]:
    """Return an owned binary mask and diagnostic metadata, with no manual ROI.

    A crop is calculated solely from the automatic mask. Its interior is
    probable foreground; the distance-transform core supplies definite
    foreground. Pixels outside the input mask are definite background. Only
    enclosed background components of at least 20 pixels are applied, and an
    area change above 25 percent is rejected. Every result still requires visual
    review; ``validated`` deliberately remains False without ground truth.
    """
    started = perf_counter()
    image = np.asarray(color_bgr)
    supplied = np.asarray(mask)
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        raise ValueError("color_bgr must be a uint8 H x W x 3 image")
    if supplied.ndim != 2 or supplied.shape != image.shape[:2]:
        raise ValueError("mask must have the same H x W dimensions as color_bgr")
    raw = (np.isfinite(supplied) & (supplied > 0)).astype(np.uint8) * 255
    raw_area = int(np.count_nonzero(raw))
    meta = {
        "method": "rgb_grabcut_enclosed_holes", "automatic": True,
        "manual_roi_used": False, "depth_used": False,
        "applied": False, "validated": False, "visual_review_required": True,
        "exterior_silhouette_preserved": True,
        "raw_area_px": raw_area, "refined_area_px": raw_area,
        "removed_area_px": 0, "removed_components": 0,
        "iterations": 3, "foreground_core_distance_fraction": 0.75,
        "max_removed_area_fraction": 0.25,
        "limitation": "RGB background appearance is not proof of a physical hole.",
    }

    def finish(result, status, reason):
        meta.update(status=status, reason=reason, elapsed_ms=(perf_counter() - started) * 1000.0)
        return result, meta

    if raw_area < 80:
        return finish(raw, "skipped_small_mask", "The instance mask is too small for stable color refinement.")
    ys, xs = np.nonzero(raw)
    height, width = raw.shape
    padding = 20
    x0, y0 = max(0, int(xs.min()) - padding), max(0, int(ys.min()) - padding)
    x1, y1 = min(width, int(xs.max()) + padding + 1), min(height, int(ys.max()) + padding + 1)
    local_mask = raw[y0:y1, x0:x1]
    local_image = np.ascontiguousarray(image[y0:y1, x0:x1])
    if np.count_nonzero(local_mask == 0) < 20:
        return finish(raw, "skipped_no_background", "Insufficient observed background around the instance.")
    # Explicit padding prevents border-touching objects from producing infinite
    # distances. It does not create artificial background colors for GrabCut.
    distance = cv2.distanceTransform(cv2.copyMakeBorder(local_mask, 1, 1, 1, 1,
                                                       cv2.BORDER_CONSTANT, value=0), cv2.DIST_L2, 5)[1:-1, 1:-1]
    if float(distance.max()) < 3:
        return finish(raw, "skipped_thin_mask", "No sufficiently thick foreground core.")
    core = distance >= float(distance.max()) * 0.75
    if np.count_nonzero(core) < 5:
        return finish(raw, "skipped_small_core", "Too few definite foreground pixels.")
    labels = np.where(local_mask > 0, cv2.GC_PR_FGD, cv2.GC_BGD).astype(np.uint8)
    labels[core] = cv2.GC_FGD
    meta.update(crop_xywh=[x0, y0, x1-x0, y1-y0], foreground_seed_area_px=int(np.count_nonzero(core)))
    try:
        # The prototype processes masks serially on the UI thread. Fix OpenCV's
        # k-means seed so freezing the same RGB frame gives repeatable contours.
        cv2.setRNGSeed(0)
        cv2.grabCut(local_image, labels, None, np.zeros((1, 65)), np.zeros((1, 65)),
                    3, cv2.GC_INIT_WITH_MASK)
    except cv2.error as exc:
        return finish(raw, "failed_grabcut", f"Automatic color refinement failed; retaining model mask: {exc}")
    foreground = np.isin(labels, (cv2.GC_FGD, cv2.GC_PR_FGD))
    removed = ((local_mask > 0) & ~foreground).astype(np.uint8)
    count, components, stats, _ = cv2.connectedComponentsWithStats(removed, 8)
    holes = np.zeros_like(local_mask, dtype=bool)
    eligible_count = 0
    boundary_rejected = 0
    for label in range(1, count):
        component = components == label
        if np.any(distance[component] <= 1.5):
            boundary_rejected += 1
            continue
        if int(stats[label, cv2.CC_STAT_AREA]) < 20:
            continue
        holes |= component
        eligible_count += 1
    removed_area = int(np.count_nonzero(holes))
    meta.update(grabcut_removed_area_px=int(np.count_nonzero(removed)),
                exterior_components_retained=boundary_rejected,
                proposed_removed_area_px=removed_area)
    if removed_area > raw_area * 0.25:
        return finish(raw, "rejected_large_change", "Proposed interior removal exceeds 25% of the mask; retaining model mask.")
    if not removed_area:
        return finish(raw, "unchanged", "No eligible enclosed background component found; hole correctness is unverified.")
    result = raw.copy()
    result[y0:y1, x0:x1][holes] = 0
    meta.update(applied=True, refined_area_px=raw_area-removed_area,
                removed_area_px=removed_area, removed_components=eligible_count)
    return finish(result, "applied_unvalidated", "Enclosed RGB background removed; visually review before aiming.")
