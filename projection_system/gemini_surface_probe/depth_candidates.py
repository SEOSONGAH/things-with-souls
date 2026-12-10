"""Measure exact RGB-D candidate pixels and validate their visible surface support.

The input XYZ image must already be aligned to the RGB frame and expressed in
metres in the COLOR optical frame. Depth validity, object-depth consistency,
and local-normal validity are deliberately separate. None is a probability or
proof of the true physical surface, especially for transparent/specular objects.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Mapping

import cv2
import numpy as np

from geometry import SurfaceEstimate, estimate_surface


@dataclass
class CandidateMeasurement:
    pixel: tuple[int, int]
    point_m: np.ndarray | None = None
    normal: np.ndarray | None = None
    depth_valid: bool = False
    surface_valid: bool = False
    normal_valid: bool = False
    status: str = "not_measured"
    reason: str = "No depth measurement has been evaluated."
    metrics: dict = field(default_factory=dict)
    fit: SurfaceEstimate | None = field(default=None, repr=False)

    @property
    def valid(self):
        """Compatibility alias: a complete XYZ plus normal is available."""
        return self.normal_valid

    @property
    def rms_m(self):
        return self.fit.rms_m if self.fit is not None else None

    @property
    def valid_fraction(self):
        return self.fit.valid_fraction if self.fit is not None else 0.0

    @property
    def sample_count(self):
        return self.fit.sample_count if self.fit is not None else 0

    def to_dict(self):
        return {
            "pixel": list(self.pixel),
            "point_m": None if self.point_m is None else self.point_m.tolist(),
            "normal": None if self.normal is None else self.normal.tolist(),
            "depth_valid": bool(self.depth_valid),
            "surface_valid": bool(self.surface_valid),
            "normal_valid": bool(self.normal_valid),
            "status": self.status, "reason": self.reason,
            "coordinate_frame": "COLOR camera optical frame: X right, Y down, Z forward",
            "units": "metres", "normal_orientation": "toward_camera",
            "exact_pixel_sample": True, "neighbor_depth_substitution": False,
            "metrics": self.metrics,
            "fit": None if self.fit is None else self.fit.to_dict(),
            "limitations": "Checks measure RGB-mask/depth consistency and local fit quality, not absolute accuracy or acoustic suitability.",
        }


def _depth_region(points, mask, jump):
    """Find a dominant visible depth component without a global Z cutoff.

    Floating-range flood fill compares each adjacent sample with its neighbor.
    A tilted/curved object can therefore span much more than ``jump`` overall.
    A farther background patch inside an RGB-filled hole remains disconnected.
    More than half of valid target samples must support the reference component;
    otherwise object membership is explicitly ambiguous.
    """
    measured = np.isfinite(points).all(axis=2) & (points[..., 2] > 0) & mask
    total = int(np.count_nonzero(mask))
    count = int(np.count_nonzero(measured))
    info = {
        "method": "dominant_adjacent_depth_component",
        "target_area_px": total, "measured_target_samples": count,
        "measured_target_fraction": float(count / total) if total else 0.0,
        "adjacent_depth_jump_m": float(jump), "required_component_fraction": .55,
        "reference_samples": 0, "reference_fraction": 0.0,
        "reference_seed_uv": None,
    }
    empty = np.zeros(mask.shape, bool)
    if count < 30 or count < total * .20:
        info["status"] = "insufficient_object_depth"
        return empty, info
    distance = cv2.distanceTransform(np.pad(mask.astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    core = measured & (distance >= max(1.0, float(distance.max()) * .35))
    pools = [core, measured] if np.count_nonzero(core) >= 20 else [measured]
    # The depth image is local and owned; MASK_ONLY also avoids changing it.
    depth = np.where(measured, points[..., 2], 0).astype(np.float32)
    seen_seeds = set()
    for pool in pools:
        ys, xs = np.nonzero(pool)
        med = float(np.median(points[ys, xs, 2]))
        difference = np.abs(points[ys, xs, 2] - med)
        order = np.lexsort((-distance[ys, xs], difference))
        index = int(order[0])
        seed = (int(xs[index]), int(ys[index]))
        if seed in seen_seeds:
            continue
        seen_seeds.add(seed)
        barrier = np.ones((mask.shape[0] + 2, mask.shape[1] + 2), np.uint8)
        barrier[1:-1, 1:-1] = (~measured).astype(np.uint8)
        cv2.floodFill(depth, barrier, seed, 0.0, loDiff=float(jump), upDiff=float(jump),
                      flags=4 | cv2.FLOODFILL_MASK_ONLY | (255 << 8))
        connected = barrier[1:-1, 1:-1] == 255
        size = int(np.count_nonzero(connected))
        if size > info["reference_samples"]:
            info.update(reference_samples=size, reference_fraction=float(size / count),
                        reference_seed_uv=list(seed))
        if size >= count * .55:
            info["status"] = "supported"
            return connected, info
    info["status"] = "ambiguous_object_depth"
    return empty, info


def measure_candidates(points_m, target_mask, candidates, *, radius_px=8,
                       max_depth_jump_m=.03, max_residual_m=.005):
    """Measure L/C/R (or another name->pixel mapping) in the same aligned frame.

    ``depth_valid`` means the exact pixel has finite XYZ and positive Z.
    ``surface_valid`` additionally means it lies inside the target mask and its
    dominant continuous depth region. ``normal_valid`` further requires a local
    plane fit. Rejected object membership retains measured XYZ for diagnosis,
    but never a normal. Invalid depth is never replaced with a nearby sample.

    The local fit is constrained by target/depth membership, so it cannot borrow
    support from the table or another RGB object. Near-edge normal rejection is
    expected and must not be presented as an invalid XYZ measurement.
    """
    points = np.asarray(points_m, dtype=np.float64)
    supplied_mask = np.asarray(target_mask)
    if points.ndim != 3 or points.shape[2] != 3 or min(points.shape[:2]) < 1:
        raise ValueError("points_m must be a nonempty H x W x 3 aligned XYZ image")
    if supplied_mask.ndim != 2 or supplied_mask.shape != points.shape[:2]:
        raise ValueError("target_mask and aligned XYZ must have identical H x W dimensions")
    if not isinstance(candidates, Mapping):
        raise ValueError("candidates must map names to (u, v) pixels")
    if not np.isfinite(radius_px) or int(radius_px) != radius_px or radius_px < 1:
        raise ValueError("radius_px must be an integer >= 1")
    if not np.isfinite(max_depth_jump_m) or max_depth_jump_m <= 0:
        raise ValueError("max_depth_jump_m must be finite and positive")
    if not np.isfinite(max_residual_m) or max_residual_m <= 0:
        raise ValueError("max_residual_m must be finite and positive")
    pixels = {}
    for name, value in candidates.items():
        try:
            raw = np.asarray(value, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError("Candidate pixel coordinates must be numeric") from exc
        if not isinstance(name, str) or not name or raw.shape != (2,) or not np.isfinite(raw).all():
            raise ValueError("Each candidate needs a nonempty string name and finite (u, v)")
        if not np.equal(raw, np.rint(raw)).all():
            raise ValueError("Candidate pixel coordinates must be integers")
        pixels[name] = tuple(map(int, raw))
    if not pixels:
        return {}
    mask = np.isfinite(supplied_mask) & (supplied_mask > 0)
    reference, region_info = _depth_region(points, mask, max_depth_jump_m)
    constrained = np.where(reference[..., None], points, np.nan)
    height, width = mask.shape
    output = {}
    for name, (u, v) in pixels.items():
        result = CandidateMeasurement((u, v), metrics={"object_depth_region": dict(region_info),
                                                       "radius_px": int(radius_px)})
        output[name] = result
        if not (0 <= u < width and 0 <= v < height):
            result.status, result.reason = "outside_image", "Candidate is outside the aligned RGB-D image."
            continue
        point = points[v, u]
        if not np.isfinite(point).all() or point[2] <= 0:
            result.status, result.reason = "invalid_depth", "No valid depth at this exact candidate pixel; no replacement was made."
            continue
        result.point_m, result.depth_valid = point.copy(), True
        if not mask[v, u]:
            result.status, result.reason = "outside_target", "Measured point is outside the candidate-generating body/object mask."
            continue
        if region_info["status"] != "supported":
            result.status = region_info["status"]
            result.reason = "Measured XYZ exists, but target depth is too sparse or ambiguous to confirm surface membership."
            continue
        if not reference[v, u]:
            result.status, result.reason = "depth_disconnected", "Measured XYZ is separated from the dominant target depth region; possible background or occlusion."
            continue
        result.surface_valid = True
        fit = estimate_surface(constrained, (u, v), radius_px=int(radius_px),
                               max_depth_jump_m=max_depth_jump_m,
                               max_residual_m=max_residual_m)
        result.fit = fit
        if fit.valid:
            result.normal = fit.normal.copy()
            result.normal_valid = True
            result.status = "ok"
            result.reason = "Exact XYZ and camera-facing local normal available; visually verify the surface."
        else:
            result.status = fit.status
            result.reason = "XYZ available; normal rejected: " + fit.reason
            if fit.status == "center_outlier":
                result.surface_valid = False
    return output
