"""Deterministic synthetic RGB-D scene; never presented as camera measurements."""
from __future__ import annotations

import numpy as np
import cv2

from camera import FrameBundle


def make_demo_frame(width: int = 640, height: int = 480) -> FrameBundle:
    fx = fy = float(width) * 0.9
    cx, cy = (width - 1) / 2, (height - 1) / 2
    vv, uu = np.mgrid[:height, :width]
    rays = np.stack(((uu - cx) / fx, (vv - cy) / fy, np.ones_like(uu)), axis=-1)
    depth = np.full((height, width), 1.4, dtype=np.float64)
    color = np.full((height, width, 3), (38, 42, 48), dtype=np.uint8)

    # Tilted planar card on the left. Intersections are exact before mild noise.
    normal = np.array([0.25, -0.1, -1.0])
    anchor = np.array([-0.22, 0.0, 0.95])
    plane_z = float(normal @ anchor) / (rays @ normal)
    card = (uu > width * 0.09) & (uu < width * 0.42)
    card &= (vv > height * 0.22) & (vv < height * 0.72)
    depth[card] = plane_z[card]
    color[card] = (150, 150, 65)

    # A vertical cylinder, 20 cm tall and 20 cm in diameter.
    cylinder_x, cylinder_z, radius = 0.18, 0.95, 0.1
    rx = rays[..., 0]
    aa = rx * rx + 1
    bb = -2 * (rx * cylinder_x + cylinder_z)
    cc = cylinder_x**2 + cylinder_z**2 - radius**2
    discriminant = bb * bb - 4 * aa * cc
    cylinder_depth = (-bb - np.sqrt(np.maximum(discriminant, 0))) / (2 * aa)
    cylinder = (discriminant >= 0) & (np.abs(rays[..., 1] * cylinder_depth) < 0.1)
    cylinder &= cylinder_depth < depth
    depth[cylinder] = cylinder_depth[cylinder]
    color[cylinder] = (90, 140, 225)
    rng = np.random.default_rng(42)
    depth += rng.normal(0, 0.00035, depth.shape)

    # Visible depth hole: clicking it must not silently return a nearby surface.
    hole = (uu - width * 0.26) ** 2 + (vv - height * 0.43) ** 2 < (width * 0.018) ** 2
    depth[hole] = 0
    color[hole] = (25, 25, 25)
    points = rays * depth[..., None]
    points[depth <= 0] = np.nan
    cv2.putText(color, "SYNTHETIC DEMO - not camera data", (12, 26),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(color, "Tilted plane", (int(width * 0.1), int(height * 0.8)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1, cv2.LINE_AA)
    cv2.putText(color, "Cylinder", (int(width * 0.63), int(height * 0.8)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1, cv2.LINE_AA)
    return FrameBundle(
        color_bgr=color, points_m=points.astype(np.float32), depth_m=depth.astype(np.float32),
        intrinsics={"fx": fx, "fy": fy, "cx": cx, "cy": cy,
                    "width": width, "height": height, "distortion": [0.0] * 8},
        metadata={"source": "synthetic_demo", "coordinate_frame": "color_optical",
                  "axes": "+X right, +Y down, +Z forward", "units": "m", "seed": 42},
    )
