"""Collect repeated live measurements at fixed pixels, without moving the camera.

Close the GUI first. This checks acquisition and repeatability, not absolute
depth accuracy or acoustic suitability. Camera and objects must remain still.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import numpy as np

from depth_probe import ProbeUI, parse_args as ui_args, write_png
from camera import CameraSource
from geometry import estimate_surface


def summarize(records):
    by_pixel = {}
    for record in records:
        for measurement in record["measurements"]:
            key = ",".join(map(str, measurement["pixel"]))
            by_pixel.setdefault(key, []).append(measurement)
    summaries = {}
    for key, measurements in by_pixel.items():
        positions = np.array([m["point_m"] for m in measurements if m["point_m"] is not None])
        accepted = [m for m in measurements if m["valid"]]
        item = {"frames": len(measurements), "position_valid_frames": len(positions),
                "normal_accepted_frames": len(accepted), "status_counts": {}}
        for measurement in measurements:
            status = measurement["status"]
            item["status_counts"][status] = item["status_counts"].get(status, 0) + 1
        if len(positions):
            item["median_xyz_m"] = np.median(positions, axis=0).tolist()
            item["std_xyz_mm"] = (positions.std(axis=0) * 1000).tolist()
            item["z_range_m"] = [float(positions[:, 2].min()), float(positions[:, 2].max())]
        projection_errors = [m["reprojection_error_px"] for m in measurements
                             if m.get("reprojection_error_px") is not None]
        if projection_errors:
            item["reprojection_error_max_px"] = max(projection_errors)
        if accepted:
            normals = np.array([m["normal"] for m in accepted])
            mean = normals.mean(axis=0)
            mean /= np.linalg.norm(mean)
            angles = np.degrees(np.arccos(np.clip(normals @ mean, -1, 1)))
            item["mean_camera_facing_normal"] = mean.tolist()
            item["normal_deviation_median_deg"] = float(np.median(angles))
            item["normal_deviation_p95_deg"] = float(np.percentile(angles, 95))
            item["median_plane_rms_mm"] = float(np.median([m["rms_m"] for m in accepted]) * 1000)
        summaries[key] = item
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pixel", type=int, nargs=2, action="append", required=True)
    parser.add_argument("--frames", type=int, default=40)
    parser.add_argument("--radius", type=int, default=12)
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "hardware_validation")
    args = parser.parse_args()
    if not 2 <= args.frames <= 300:
        parser.error("--frames must be in [2, 300]")
    target = args.output / ("repeat_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    target.mkdir(parents=True, exist_ok=False)
    records = []
    last_success = time.monotonic()
    first_frame = None
    with CameraSource() as camera:
        while len(records) < args.frames:
            frame = camera.read(timeout_ms=200)
            if frame is None:
                if time.monotonic() - last_success > 15:
                    raise RuntimeError("No usable frame for 15 seconds.")
                continue
            last_success = time.monotonic()
            if first_frame is None:
                first_frame = frame
            if records and frame.metadata["color_frame_index"] == records[-1]["color_frame_index"]:
                continue
            measurements = []
            for pixel in args.pixel:
                result = estimate_surface(frame.points_m, tuple(pixel), radius_px=args.radius)
                item = result.to_dict()
                item.pop("inlier_pixels", None)
                item["reprojection_error_px"] = None
                if result.point_m is not None:
                    projected = frame.project(np.asarray(result.point_m)[None])[0]
                    if np.isfinite(projected).all():
                        item["reprojection_error_px"] = float(np.linalg.norm(projected - pixel))
                measurements.append(item)
            records.append({"color_frame_index": frame.metadata["color_frame_index"],
                            "color_timestamp_ms": frame.metadata["color_timestamp_ms"],
                            "depth_timestamp_ms": frame.metadata["depth_timestamp_ms"],
                            "measurements": measurements})
    write_png(target / "first_color.png", first_frame.color_bgr)
    write_png(target / "last_color.png", frame.color_bgr)
    np.savez_compressed(target / "first_frame.npz", color_bgr=first_frame.color_bgr,
                        points_m=first_frame.points_m, depth_m=first_frame.depth_m)
    rendered = ProbeUI(ui_args(["--output", str(target), "--radius", str(args.radius)]))
    rendered.set_frame(first_frame)
    for pixel in args.pixel:
        rendered.select_pixel(tuple(pixel))
        write_png(target / f"pixel_{pixel[0]}_{pixel[1]}.png", rendered.render())
    report = {"collected_at_utc": datetime.now(timezone.utc).isoformat(),
              "camera": first_frame.metadata, "intrinsics": first_frame.intrinsics,
              "frames": len(records), "radius_px": args.radius,
              "timestamp_span_s": (records[-1]["color_timestamp_ms"] - records[0]["color_timestamp_ms"]) / 1000,
              "summary": summarize(records), "records": records,
              "interpretation": "Fixed image pixels; motion changes the sampled surface. Repeatability is not absolute accuracy. Reprojection is an internal consistency check."}
    (target / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"folder": str(target), "frames": len(records), "summary": report["summary"]}, indent=2))


if __name__ == "__main__":
    main()
