"""Local surface measurements from a calibrated, organized XYZ image.

Input XYZ is in metres in the camera optical frame (x right, y down, z
forward). This module does not infer missing depths, undo lens distortion,
or identify an object's material. A good plane fit is NOT proof that a
transparent/specular surface was measured correctly.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np


@dataclass
class SurfaceEstimate:
    pixel: tuple[int, int]
    point_m: np.ndarray | None
    normal: np.ndarray | None = None
    valid: bool = False
    status: str = "not_estimated"
    reason: str = ""
    rms_m: float | None = None
    inlier_ratio: float = 0.0
    sample_count: int = 0
    inlier_count: int = 0
    valid_fraction: float = 0.0
    patch_bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    inlier_pixels: np.ndarray = field(
        default_factory=lambda: np.empty((0, 2), dtype=np.int32)
    )
    eigenvalue_ratio: float | None = None

    def to_dict(self) -> dict:
        """JSON-safe result; all geometric lengths are metres."""
        return {
            "pixel": list(self.pixel),
            "point_m": None if self.point_m is None else self.point_m.tolist(),
            "normal": None if self.normal is None else self.normal.tolist(),
            "normal_orientation": "toward_camera",
            "valid": self.valid,
            "status": self.status,
            "reason": self.reason,
            "rms_m": self.rms_m,
            "inlier_ratio": self.inlier_ratio,
            "sample_count": self.sample_count,
            "inlier_count": self.inlier_count,
            "valid_fraction": self.valid_fraction,
            "patch_bounds": list(self.patch_bounds),
            "inlier_pixels": self.inlier_pixels.tolist(),
            "eigenvalue_ratio": self.eigenvalue_ratio,
        }


def _plane(points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    centroid = points.mean(axis=0)
    centered = points - centroid
    covariance = centered.T @ centered / len(points)
    values, vectors = np.linalg.eigh(covariance)
    return centroid, vectors[:, 0], np.maximum(values, 0.0)


def _component(mask: np.ndarray, seed: tuple[int, int]) -> np.ndarray:
    """Eight-connected image support containing the clicked pixel."""
    result = np.zeros_like(mask, dtype=bool)
    sy, sx = seed
    if not mask[sy, sx]:
        return result
    pending = deque([(sy, sx)])
    result[sy, sx] = True
    height, width = mask.shape
    while pending:
        y, x = pending.popleft()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                ny, nx = y + dy, x + dx
                if (
                    0 <= ny < height
                    and 0 <= nx < width
                    and mask[ny, nx]
                    and not result[ny, nx]
                ):
                    result[ny, nx] = True
                    pending.append((ny, nx))
    return result


def estimate_surface(
    points_m: np.ndarray,
    pixel: tuple[int, int],
    radius_px: int = 12,
    max_depth_jump_m: float = 0.03,
    min_points: int = 30,
    max_residual_m: float = 0.005,
) -> SurfaceEstimate:
    """Return the clicked 3D sample and, when supported, a local plane normal.

    The square image patch is depth-gated around the clicked sample and
    restricted to its connected component. At least 70% patch support and
    80% robust plane inliers are required; points close to an object boundary
    will therefore often be rejected. A deterministic RANSAC fit protects
    against isolated outliers, then PCA refines the normal. The residual and
    eigenvalue ratio describe local planarity, not sensor accuracy or a
    calibrated confidence probability. Curved surfaces are local plane
    approximations whose answer depends on the patch radius.

    Invalid clicked depth is never replaced by a neighboring sample. A
    valid clicked point can be returned with ``valid=False`` when its normal
    cannot be supported. No normal is returned for a rejected fit.
    """
    points_m = np.asarray(points_m)
    if points_m.ndim != 3 or points_m.shape[2] != 3:
        raise ValueError("points_m must have shape (height, width, 3)")
    if radius_px < 1 or int(radius_px) != radius_px:
        raise ValueError("radius_px must be an integer >= 1")
    if min_points < 3:
        raise ValueError("min_points must be >= 3")
    if not np.isfinite(max_depth_jump_m) or max_depth_jump_m <= 0:
        raise ValueError("max_depth_jump_m must be finite and positive")
    if not np.isfinite(max_residual_m) or max_residual_m <= 0:
        raise ValueError("max_residual_m must be finite and positive")

    u, v = int(pixel[0]), int(pixel[1])
    height, width = points_m.shape[:2]
    result = SurfaceEstimate(pixel=(u, v), point_m=None)

    def reject(status: str, reason: str) -> SurfaceEstimate:
        result.status, result.reason = status, reason
        return result

    if not (0 <= u < width and 0 <= v < height):
        return reject("outside_image", "Click inside the RGB image.")

    radius_px = int(radius_px)
    x0, x1 = max(0, u - radius_px), min(width, u + radius_px + 1)
    y0, y1 = max(0, v - radius_px), min(height, v + radius_px + 1)
    result.patch_bounds = (x0, y0, x1, y1)
    point = points_m[v, u].astype(np.float64)
    if not np.isfinite(point).all() or point[2] <= 0:
        return reject("invalid_depth", "No valid depth at the clicked pixel; click elsewhere.")
    result.point_m = point.copy()

    patch = points_m[y0:y1, x0:x1].astype(np.float64)
    measured = np.isfinite(patch).all(axis=2) & (patch[..., 2] > 0)
    gated = measured & (np.abs(patch[..., 2] - point[2]) <= max_depth_jump_m)
    support = _component(gated, (v - y0, u - x0))
    local_y, local_x = np.nonzero(support)
    support_points = patch[support]
    result.sample_count = len(support_points)
    result.valid_fraction = float(support.mean())
    if result.sample_count < min_points:
        return reject("too_few_points", "Too few connected depth samples for a normal.")
    if result.valid_fraction < 0.70:
        return reject("edge_or_holes", "Patch crosses a depth edge or contains too many holes.")

    # A fixed seed makes the same saved frame produce the same measurement.
    rng = np.random.default_rng(0)
    threshold = max_residual_m * 1.5
    best_mask = np.zeros(result.sample_count, dtype=bool)
    best_count, best_error = 0, np.inf

    def consider(centroid: np.ndarray, normal: np.ndarray) -> None:
        nonlocal best_mask, best_count, best_error
        distances = np.abs((support_points - centroid) @ normal)
        mask = distances <= threshold
        count = int(mask.sum())
        error = float(np.mean(distances[mask] ** 2)) if count else np.inf
        if count > best_count or (count == best_count and error < best_error):
            best_mask, best_count, best_error = mask, count, error

    centroid, normal, _ = _plane(support_points)
    consider(centroid, normal)
    for _ in range(64):
        a, b, c = support_points[rng.choice(result.sample_count, 3, replace=False)]
        candidate = np.cross(b - a, c - a)
        length = np.linalg.norm(candidate)
        if length > 1e-12:
            consider(a, candidate / length)

    result.inlier_count = best_count
    result.inlier_ratio = float(best_count / result.sample_count)
    if best_count < min_points or result.inlier_ratio < 0.80:
        return reject("mixed_surface", "Patch has competing surfaces or excessive depth noise.")

    # Refine and reclassify to avoid keeping the normal of a noisy 3-point fit.
    for _ in range(3):
        centroid, normal, eigenvalues = _plane(support_points[best_mask])
        distances = np.abs((support_points - centroid) @ normal)
        refined = distances <= threshold
        if np.array_equal(refined, best_mask) or int(refined.sum()) < min_points:
            break
        best_mask = refined
    centroid, normal, eigenvalues = _plane(support_points[best_mask])
    residuals = (support_points[best_mask] - centroid) @ normal
    result.rms_m = float(np.sqrt(np.mean(residuals**2)))
    result.inlier_count = int(best_mask.sum())
    result.inlier_ratio = float(result.inlier_count / result.sample_count)
    result.inlier_pixels = np.column_stack(
        (local_x[best_mask] + x0, local_y[best_mask] + y0)
    ).astype(np.int32)
    if result.inlier_ratio < 0.80:
        return reject("mixed_surface", "Patch has competing surfaces or excessive depth noise.")

    # A line or a sub-millimetre footprint cannot constrain a useful normal.
    if eigenvalues[1] < 0.0005**2 or eigenvalues[1] < eigenvalues[2] * 0.01:
        return reject("degenerate_patch", "Samples do not span a stable two-dimensional surface.")
    result.eigenvalue_ratio = float(eigenvalues[0] / eigenvalues[1])
    if result.rms_m > max_residual_m or result.eigenvalue_ratio > 0.15:
        return reject("not_planar", "Local surface is too curved or noisy at this patch size.")
    if abs(float((point - centroid) @ normal)) > threshold:
        return reject("center_outlier", "Clicked depth disagrees with the surrounding surface.")

    # This is a convention, not a recovered physical inside/outside label.
    if float(normal @ point) > 0:
        normal = -normal
    result.normal = normal / np.linalg.norm(normal)
    result.valid = True
    result.status = "ok"
    result.reason = "Local plane estimate; fit quality is not absolute depth accuracy."
    return result
