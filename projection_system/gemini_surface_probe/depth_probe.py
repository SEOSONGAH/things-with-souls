"""Gemini 2 surface probe: click a frozen RGB-D frame, inspect and save a local fit."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

from camera import CameraSource, FrameBundle, list_devices
from geometry import estimate_surface

WINDOW = "Gemini 2 | Surface Probe"
ROOT = Path(__file__).resolve().parent


def write_png(path: Path, image: np.ndarray) -> None:
    """imwrite is unreliable with Korean paths on some OpenCV Windows builds."""
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise OSError(f"Could not encode {path.name}")
    encoded.tofile(str(path))


class ProbeUI:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.frame: FrameBundle | None = None
        self.frozen = False
        self.pixel: tuple[int, int] | None = None
        self.estimate = None
        self.radius = args.radius
        self.display_scale = 1.0
        self.view_width = 0
        self.view_height = 0
        self.depth_view = False
        self.message = "Click a surface to freeze and inspect."
        self.source_message = ""
        self.last_render: np.ndarray | None = None

    def set_frame(self, frame: FrameBundle) -> None:
        self.frame = frame

    def analyze(self) -> None:
        if self.frame is not None and self.pixel is not None:
            self.estimate = estimate_surface(
                self.frame.points_m, self.pixel, radius_px=self.radius,
                max_depth_jump_m=self.args.depth_jump_mm / 1000,
                max_residual_m=self.args.max_residual_mm / 1000,
            )

    def select_pixel(self, pixel: tuple[int, int]) -> None:
        if self.frame is None:
            return
        self.pixel = pixel
        self.frozen = True
        self.analyze()
        self.message = "Snapshot held. SPACE resumes live; S saves this measurement."

    def mouse(self, event, x, y, flags, param) -> None:
        if event == cv2.EVENT_LBUTTONDOWN and self.frame is not None:
            if 0 <= x < self.view_width and 0 <= y < self.view_height:
                u = min(self.frame.color_bgr.shape[1] - 1, int(x / self.display_scale))
                v = min(self.frame.color_bgr.shape[0] - 1, int(y / self.display_scale))
                self.select_pixel((u, v))

    def resume(self) -> None:
        self.frozen = False
        self.pixel = None
        self.estimate = None
        self.message = "Live view. Click a surface to freeze and inspect."

    def render(self) -> np.ndarray:
        assert self.frame is not None
        frame = self.frame
        h, w = frame.color_bgr.shape[:2]
        self.display_scale = min(1.0, self.args.view_width / w)
        self.view_width = int(round(w * self.display_scale))
        self.view_height = int(round(h * self.display_scale))
        if self.depth_view:
            valid = np.isfinite(frame.depth_m) & (frame.depth_m > 0)
            z = np.nan_to_num(frame.depth_m, nan=0.0, posinf=0.0, neginf=0.0)
            normalized = np.clip((z - 0.2) / 1.8, 0, 1)
            view = cv2.applyColorMap((normalized * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
            view[~valid] = 0
        else:
            view = frame.color_bgr.copy()
        view = cv2.resize(view, (self.view_width, self.view_height))

        def xy(pixel):
            return tuple(int(round(float(x) * self.display_scale)) for x in pixel)

        if self.pixel is not None:
            center = xy(self.pixel)
            cv2.drawMarker(view, center, (0, 240, 255), cv2.MARKER_CROSS, 18, 2)
            rad = max(1, int(self.radius * self.display_scale))
            cv2.rectangle(view, (center[0] - rad, center[1] - rad),
                          (center[0] + rad, center[1] + rad), (0, 240, 255), 1)
        estimate = self.estimate
        if estimate is not None and estimate.valid:
            for point in estimate.inlier_pixels[::max(1, len(estimate.inlier_pixels) // 120)]:
                cv2.circle(view, xy(point), 1, (100, 235, 100), -1)
            try:
                origin = np.asarray(estimate.point_m, dtype=float)
                normal = np.asarray(estimate.normal, dtype=float)
                projected = frame.project(np.stack((origin, origin + 0.06 * normal)))
                if np.isfinite(projected).all() and np.max(np.abs(projected)) < 10000:
                    a, b = xy(projected[0]), xy(projected[1])
                    if np.linalg.norm(np.subtract(a, b)) >= 3:
                        cv2.arrowedLine(view, a, b, (40, 220, 255), 2, tipLength=0.25)
                    else:
                        cv2.circle(view, a, 10, (40, 220, 255), 2)
            except (ValueError, RuntimeError, AttributeError):
                # Numeric vector remains visible if overlay projection is unavailable.
                pass

        panel_width = 450
        canvas = np.full((max(650, self.view_height + 70), self.view_width + panel_width, 3),
                         (24, 26, 31), dtype=np.uint8)
        canvas[:self.view_height, :self.view_width] = view
        px, yy = self.view_width + 18, 30

        def line(text, color=(220, 225, 235), size=0.49, gap=25):
            nonlocal yy
            cv2.putText(canvas, str(text), (px, yy), cv2.FONT_HERSHEY_SIMPLEX,
                        size, color, 1, cv2.LINE_AA)
            yy += gap

        is_demo = frame.metadata.get("source") == "synthetic_demo"
        line("SYNTHETIC DEMO" if is_demo else "GEMINI 2 / RGB-D", (90, 200, 255), 0.65, 34)
        line("FROZEN SNAPSHOT" if self.frozen else "LIVE - click to inspect",
             (90, 220, 150) if self.frozen else (210, 210, 210))
        line("Camera frame: X right / Y down / Z forward")
        line("Position: metres | normal: unit vector")
        line(f"Patch radius: {self.radius} px   [ / ] to change", gap=32)
        if estimate is None:
            line("Select an interior surface, away from edges.")
            line("Green dots: samples used in the local fit.")
        else:
            line(f"Pixel: u={self.pixel[0]}, v={self.pixel[1]}")
            line("FIT ACCEPTED" if estimate.valid else "FIT REJECTED",
                 (100, 240, 130) if estimate.valid else (100, 150, 255), gap=27)
            if estimate.point_m is not None:
                for axis, value in zip("XYZ", estimate.point_m):
                    line(f"{axis}: {float(value):+.4f} m")
            else:
                line("No valid depth at the clicked pixel.")
            if estimate.normal is not None and estimate.valid:
                nx, ny, nz = estimate.normal
                line(f"n: ({nx:+.3f}, {ny:+.3f}, {nz:+.3f})")
                angle = np.degrees(np.arccos(np.clip(-nz, -1, 1)))
                line(f"Normal angle to camera -Z: {angle:.1f} deg")
                line("Normal sign is oriented toward the camera.")
            line(f"Samples / inliers: {estimate.sample_count} / {estimate.inlier_count}")
            if estimate.rms_m is not None:
                line(f"Local plane RMS: {estimate.rms_m * 1000:.2f} mm")
            line(f"Patch coverage: {estimate.valid_fraction * 100:.0f}%")
            # Wrap machine-readable reason without requiring CJK desktop fonts.
            import textwrap
            for chunk in textwrap.wrap(estimate.reason, width=51):
                line(chunk, (170, 195, 225), size=0.43, gap=20)
        yy = max(yy + 15, 455)
        line("SPACE  freeze / resume", gap=23)
        line("D      RGB / depth (0.2-2.0 m color scale)", gap=23)
        line("S      save snapshot + measurement", gap=23)
        line("C      clear selection     Q / ESC  quit", gap=29)
        line("Fit quality is NOT calibrated sensor accuracy.", (150, 175, 205), 0.42, 21)
        line("Transparency / false depth may still pass a fit.", (150, 175, 205), 0.42, 21)
        line("No speaker aiming or acoustic measurement yet.", (150, 175, 205), 0.42, 21)
        for i, text in enumerate((self.message, self.source_message)):
            cv2.putText(canvas, text[:110], (12, self.view_height + 26 + 23 * i),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.44, (220, 225, 235), 1, cv2.LINE_AA)
        self.last_render = canvas
        return canvas

    def save(self) -> Path | None:
        if self.frame is None or self.estimate is None:
            self.message = "Select a surface before saving."
            return None
        when = datetime.now().astimezone()
        target = self.args.output / when.strftime("%Y%m%d_%H%M%S_%f")
        target.mkdir(parents=True, exist_ok=False)
        frame = self.frame
        record = {
            "schema_version": 1,
            "saved_at": when.isoformat(),
            "coordinate_frame": "color_optical",
            "axes": "+X right, +Y down, +Z forward",
            "position_units": "m",
            "normal_orientation": "toward_camera",
            "pixel_uv": list(self.pixel),
            "fit_parameters": {"radius_px": self.radius,
                               "max_depth_jump_m": self.args.depth_jump_mm / 1000,
                               "max_residual_m": self.args.max_residual_mm / 1000},
            "measurement": self.estimate.to_dict(),
            "camera": frame.metadata,
            "intrinsics": frame.intrinsics,
            "limitations": "Local geometric fit, not calibrated accuracy; transparent false surfaces may pass.",
        }
        (target / "measurement.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        np.savez_compressed(target / "frame.npz", color_bgr=frame.color_bgr,
                            points_m=frame.points_m, depth_m=frame.depth_m)
        write_png(target / "color.png", frame.color_bgr)
        write_png(target / "overlay.png", self.render())
        self.message = f"Saved: {target.name} (see output folder)"
        print(f"Saved measurement: {target}", flush=True)
        return target


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Use a labeled synthetic scene without a camera")
    parser.add_argument("--list-devices", action="store_true", help="List connected Orbbec cameras and exit")
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--width", type=int, default=640, help="Preferred RGB stream width")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--radius", type=int, default=12, help="Local patch radius in image pixels")
    parser.add_argument("--depth-jump-mm", type=float, default=30)
    parser.add_argument("--max-residual-mm", type=float, default=5)
    parser.add_argument("--view-width", type=int, default=960)
    parser.add_argument("--output", type=Path, default=ROOT / "captures")
    parser.add_argument("--headless", action="store_true", help="Capture one frame and exit (no desktop window)")
    parser.add_argument("--pixel", type=int, nargs=2, metavar=("U", "V"), help="Click pixel for headless validation")
    args = parser.parse_args(argv)
    if not 3 <= args.radius <= 60:
        parser.error("--radius must be between 3 and 60 pixels")
    if args.width < 160 or args.fps < 1 or args.view_width < 320:
        parser.error("Invalid width, fps, or view-width")
    if args.depth_jump_mm <= 0 or args.max_residual_mm <= 0:
        parser.error("Depth jump and residual thresholds must be positive")
    if args.device_index < 0:
        parser.error("--device-index must be nonnegative")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.list_devices:
        try:
            devices = list_devices()
            print(json.dumps(devices, ensure_ascii=False, indent=2))
            if not devices:
                print("No Orbbec camera found. Connect Gemini 2 directly to a USB 3 port using a data cable.")
            return 0
        except (RuntimeError, ImportError) as exc:
            print(f"Camera error: {exc}", file=sys.stderr)
            return 1
    ui = ProbeUI(args)
    source = None
    window_created = False
    try:
        if args.demo:
            from demo import make_demo_frame
            ui.set_frame(make_demo_frame())
        else:
            print("Opening Gemini 2. Close Orbbec Viewer and other camera applications first.", flush=True)
            source = CameraSource(device_index=args.device_index, width=args.width, fps=args.fps)
            source.start()
        started = time.monotonic()
        last_frame_at = started
        while True:
            if source is not None and not ui.frozen:
                frame = source.read(timeout_ms=100)
                if frame is not None:
                    ui.set_frame(frame)
                    last_frame_at = time.monotonic()
                    ui.source_message = ""
                elif source.warming_up:
                    ui.source_message = "Camera exposure settling: discarding startup frames."
                elif time.monotonic() - last_frame_at > 2:
                    ui.source_message = "NO NEW FRAME: check cable / camera connection."
                if time.monotonic() - last_frame_at > 10:
                    raise RuntimeError("No camera frames for 10 seconds. Check USB connection and close other camera apps.")
            if ui.frame is None:
                continue
            if args.headless:
                h, w = ui.frame.color_bgr.shape[:2]
                pixel = tuple(args.pixel) if args.pixel else (w // 2, h // 2)
                if not (0 <= pixel[0] < w and 0 <= pixel[1] < h):
                    raise ValueError(f"Pixel {pixel} outside image size {w} x {h}")
                ui.select_pixel(pixel)
                ui.save()
                summary = ui.estimate.to_dict()
                summary.pop("inlier_pixels", None)
                print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
                return 0
            if not window_created:
                cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
                cv2.setMouseCallback(WINDOW, ui.mouse)
                window_created = True
            cv2.imshow(WINDOW, ui.render())
            key = cv2.waitKey(25) & 0xFF
            if key in (27, ord("q"), ord("Q")):
                break
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
            if key == 32:
                if ui.frozen:
                    ui.resume()
                    last_frame_at = time.monotonic()
                else:
                    ui.frozen = True
                    ui.message = "Snapshot held. Click a surface; SPACE resumes live."
            elif key in (ord("s"), ord("S")):
                ui.save()
            elif key in (ord("d"), ord("D")):
                ui.depth_view = not ui.depth_view
            elif key in (ord("c"), ord("C")):
                ui.pixel = None
                ui.estimate = None
            elif key in (ord("["), ord("]")):
                ui.radius = int(np.clip(ui.radius + (2 if key == ord("]") else -2), 3, 60))
                ui.analyze()
        return 0
    except (RuntimeError, ImportError, OSError, ValueError, cv2.error) as exc:
        print(f"Surface probe error: {exc}", file=sys.stderr)
        print("See README.md troubleshooting. Synthetic check: python app.py --demo", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if source is not None:
            source.close()
        if window_created:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    raise SystemExit(main())
