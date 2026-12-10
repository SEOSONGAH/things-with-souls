"""Calibrated Gemini 2 RGB-D capture through Orbbec SDK v2.

The SDK is imported lazily so demo/replay modes do not require camera drivers.
All returned XYZ values are metres in the COLOR optical frame: right, down,
forward. D2C alignment is a geometric resampling operation, not a raw depth
measurement at every RGB pixel. No extra smoothing or hole-filling is applied.

API references (checked December 2026):
https://github.com/orbbec/pyorbbecsdk/tree/v2-main/examples/beginner
https://github.com/orbbec/OrbbecSDK_v2/blob/main/src/filter/publicfilters/Align.cpp
https://github.com/orbbec/OrbbecSDK_v2/blob/main/include/libobsensor/h/Frame.h
"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, Callable

import numpy as np


class CameraError(RuntimeError):
    """Actionable error suitable for displaying without a Python traceback."""


@dataclass
class FrameBundle:
    color_bgr: np.ndarray
    points_m: np.ndarray
    depth_m: np.ndarray
    intrinsics: dict[str, Any]
    metadata: dict[str, Any] = field(default_factory=dict)
    _projector: Callable[[np.ndarray], np.ndarray] | None = field(
        default=None, repr=False, compare=False
    )

    def project(self, points_m: np.ndarray) -> np.ndarray:
        """Project N x 3 optical-frame points to N x 2 image coordinates."""
        if self._projector is not None:
            return self._projector(points_m)
        return project_points(points_m, self.intrinsics)


def project_points(points_m: np.ndarray, intrinsics: dict[str, Any]) -> np.ndarray:
    """Project saved/synthetic points with the recorded camera model.

    Unsupported lens models fail explicitly rather than silently drawing an
    incorrect normal. Live frames use the SDK projector instead.
    """
    import cv2

    points = np.asarray(points_m, dtype=np.float64).reshape(-1, 3)
    result = np.full((len(points), 2), np.nan, dtype=np.float64)
    valid = np.all(np.isfinite(points), axis=1) & (points[:, 2] > 0)
    if not np.any(valid):
        return result
    matrix = np.array([
        [intrinsics["fx"], 0, intrinsics["cx"]],
        [0, intrinsics["fy"], intrinsics["cy"]],
        [0, 0, 1],
    ], dtype=np.float64)
    model = str(intrinsics.get("distortion_model", "NONE")).split(".")[-1]
    distortion = np.asarray(intrinsics.get("distortion", [0] * 8), dtype=np.float64)
    if model == "NONE" or not np.any(distortion):
        distortion = np.zeros(8, dtype=np.float64)
    elif model not in ("BROWN_CONRADY", "BROWN_CONRADY_K6"):
        raise CameraError(f"Replay projection does not support lens model {model}.")
    projected, _ = cv2.projectPoints(points[valid], np.zeros(3), np.zeros(3), matrix, distortion)
    result[valid] = projected.reshape(-1, 2)
    return result


def _load_sdk():
    try:
        sdk = import_module("pyorbbecsdk")
    except (ImportError, OSError) as exc:
        raise CameraError(
            "Orbbec SDK could not load. Run setup.ps1 first (pyorbbecsdk2), "
            "then use the project's Python environment. "
            f"Original error: {exc}"
        ) from exc
    if not hasattr(sdk, "AlignFilter") or not hasattr(sdk.Filter, "set_config_value"):
        raise CameraError("This application requires Orbbec SDK v2 / pyorbbecsdk2, not the legacy v1 wrapper.")
    return sdk


def _optional_call(obj, method: str, default=None):
    try:
        return getattr(obj, method)()
    except Exception:
        return default


def list_devices() -> list[dict[str, Any]]:
    """Enumerate cameras without starting streams or modifying device settings."""
    sdk = _load_sdk()
    try:
        context = sdk.Context()
        devices = context.query_devices()
        return [
            {
                "index": i,
                "name": devices.get_device_name_by_index(i),
                "serial": devices.get_device_serial_number_by_index(i),
                "connection": devices.get_device_connection_type_by_index(i),
            }
            for i in range(devices.get_count())
        ]
    except Exception as exc:
        raise CameraError(f"Could not enumerate Orbbec cameras. Close Orbbec Viewer and check the USB connection. {exc}") from exc


def _profiles(pipeline, sensor) -> list:
    items = pipeline.get_stream_profile_list(sensor)
    return [items.get_stream_profile_by_index(i).as_video_stream_profile()
            for i in range(items.get_count())]


def _choose_profiles(color_profiles, depth_profiles, sdk, width: int, fps: int):
    """Choose actual advertised profiles with matching frame rates."""
    color_formats = (sdk.OBFormat.RGB, sdk.OBFormat.BGR, sdk.OBFormat.MJPG,
                     sdk.OBFormat.YUYV, sdk.OBFormat.UYVY)
    depth_formats = (sdk.OBFormat.Y16, sdk.OBFormat.Z16)
    colors = [p for p in color_profiles if p.get_format() in color_formats
              and 640 <= p.get_width() <= 1920 and p.get_fps() <= 30]
    depths = [p for p in depth_profiles if p.get_format() in depth_formats
              and p.get_width() >= 640 and p.get_fps() <= 30]
    pairs = [(c, d) for c in colors for d in depths if c.get_fps() == d.get_fps()]
    if not pairs:
        raise CameraError(
            "No compatible RGB + Y16/Z16 depth profiles at matching rates were found. "
            "Use a USB 3 data cable/port and check SDK/firmware compatibility in Orbbec Viewer."
        )
    def score(pair):
        c, d = pair
        return (abs(c.get_fps() - fps), abs(c.get_width() - width),
                color_formats.index(c.get_format()), abs(d.get_width() - max(width, 640)),
                abs(c.get_height() / c.get_width() - 0.75))
    return min(pairs, key=score)


def _profile_info(profile) -> dict[str, Any]:
    return {"width": profile.get_width(), "height": profile.get_height(),
            "fps": profile.get_fps(), "format": str(profile.get_format())}


def _is_supported_device_name(name: str) -> bool:
    """Accept the SDK's Gemini2 spelling without admitting Gemini 2 XL/210."""
    compact = "".join(str(name).lower().split())
    if compact.startswith("orbbec"):
        compact = compact[len("orbbec"):]
    return compact in ("gemini2", "gemini2l")


def _camera_model(profile) -> dict[str, Any]:
    intrinsic = profile.get_intrinsic()
    distortion = profile.get_distortion()
    return {
        "fx": float(intrinsic.fx), "fy": float(intrinsic.fy),
        "cx": float(intrinsic.cx), "cy": float(intrinsic.cy),
        "width": int(intrinsic.width), "height": int(intrinsic.height),
        "distortion_model": str(distortion.model).split(".")[-1],
        # OpenCV order, not the order of fields in OBCameraDistortion.
        "distortion": [float(getattr(distortion, k))
                       for k in ("k1", "k2", "p1", "p2", "k3", "k4", "k5", "k6")],
    }


def _color_bgr(frame, sdk) -> np.ndarray:
    import cv2

    width, height = frame.get_width(), frame.get_height()
    data = np.frombuffer(frame.get_data(), dtype=np.uint8)
    fmt = frame.get_format()
    if fmt == sdk.OBFormat.MJPG:
        image = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (height, width):
            raise CameraError("Could not decode the camera's MJPG frame.")
        return image
    channels = 3 if fmt in (sdk.OBFormat.RGB, sdk.OBFormat.BGR) else 2
    if data.size != width * height * channels:
        raise CameraError("Unexpected color buffer length; refusing to reshape padded or truncated data.")
    image = data.reshape(height, width, channels)
    if fmt == sdk.OBFormat.RGB:
        return cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    if fmt == sdk.OBFormat.BGR:
        return image.copy()
    if fmt == sdk.OBFormat.YUYV:
        return cv2.cvtColor(image, cv2.COLOR_YUV2BGR_YUY2)
    if fmt == sdk.OBFormat.UYVY:
        return cv2.cvtColor(image, cv2.COLOR_YUV2BGR_UYVY)
    raise CameraError(f"Unsupported color format: {fmt}")


def _organized_points(points_frame, height: int, width: int) -> np.ndarray:
    """Keep invalid pixels in place; never compact the cloud before reshaping."""
    raw = np.frombuffer(points_frame.get_data(), dtype=np.float32)
    if raw.size != height * width * 3:
        raise CameraError("SDK point cloud is not organized at RGB resolution; refusing a wrong pixel-to-point mapping.")
    scale_mm = float(points_frame.get_position_value_scale())
    if not np.isfinite(scale_mm) or scale_mm <= 0:
        raise CameraError("SDK returned an invalid point coordinate scale.")
    points = raw.reshape(height, width, 3).copy() * (scale_mm / 1000.0)
    invalid = ~np.all(np.isfinite(points), axis=2) | (points[:, :, 2] <= 0)
    points[invalid] = np.nan
    return points


def _sdk_projector(sdk, profile):
    intrinsic, distortion = profile.get_intrinsic(), profile.get_distortion()
    identity = sdk.OBExtrinsic()
    identity.rot = np.eye(3, dtype=np.float32)
    identity.transform = np.zeros(3, dtype=np.float32)
    def project(points_m):
        points = np.asarray(points_m, dtype=np.float64).reshape(-1, 3)
        result = np.full((len(points), 2), np.nan)
        for i, xyz in enumerate(points):
            if not np.all(np.isfinite(xyz)) or xyz[2] <= 0:
                continue
            p = sdk.OBPoint3f()
            p.x, p.y, p.z = (float(value * 1000) for value in xyz)
            uv = sdk.transformation3dto2d(p, intrinsic, distortion, identity)
            result[i] = uv.x, uv.y
        return result
    return project


class CameraSource:
    """One selected camera, with explicit start/close and bounded read timeout."""

    def __init__(self, device_index: int = 0, width: int = 640, fps: int = 30,
                 warmup_frames: int = 30):
        if not isinstance(warmup_frames, int) or warmup_frames < 0:
            raise ValueError("warmup_frames must be a non-negative integer")
        self.device_index = device_index
        self.width = width
        self.fps = fps
        self.warmup_frames = warmup_frames
        self._warmup_remaining = warmup_frames
        self._warmup_discarded = 0
        self.pipeline = None
        self.context = None
        self._sdk = None
        self._started = False
        self._align = None
        self._cloud = None
        self._projector = None
        self._intrinsics = None
        self.metadata: dict[str, Any] = {}

    def start(self):
        if self._started:
            return self
        self._warmup_remaining = self.warmup_frames
        self._warmup_discarded = 0
        sdk = self._sdk = _load_sdk()
        try:
            self.context = sdk.Context()
            devices = self.context.query_devices()
            count = devices.get_count()
            if count == 0:
                raise CameraError("No Orbbec camera found. Connect Gemini 2 with a USB 3 data cable; close Orbbec Viewer and other camera programs.")
            if not 0 <= self.device_index < count:
                raise CameraError(f"Camera index {self.device_index} is unavailable; found {count} camera(s). Run --list-devices.")
            device = devices.get_device_by_index(self.device_index)
            info = device.get_device_info()
            name = info.get_name()
            if not _is_supported_device_name(name):
                raise CameraError(f"Selected device is {name!r}; this prototype is configured for Gemini 2 / Gemini 2 L.")
            self.pipeline = sdk.Pipeline(device)
            color, depth = _choose_profiles(
                _profiles(self.pipeline, sdk.OBSensorType.COLOR_SENSOR),
                _profiles(self.pipeline, sdk.OBSensorType.DEPTH_SENSOR),
                sdk, self.width, self.fps,
            )
            config = sdk.Config()
            config.enable_stream(color)
            config.enable_stream(depth)
            config.set_frame_aggregate_output_mode(sdk.OBFrameAggregateOutputMode.FULL_FRAME_REQUIRE)
            self.pipeline.enable_frame_sync()
            self._align = sdk.AlignFilter(align_to_stream=sdk.OBStreamType.COLOR_STREAM)
            # The raw RGB image remains distorted, so D2C must use its distortion.
            self._align.set_config_value("TargetDistortion", 1)
            self._align.set_config_value("MatchTargetRes", 1)
            # SDK alignment may still rasterize a depth sample over >1 pixel.
            self._align.set_config_value("GapFillCopy", 0)
            self._cloud = sdk.PointCloudFilter()
            self._cloud.set_create_point_format(sdk.OBFormat.POINT)
            self._cloud.set_config_value("outputZeroPoint", 1)
            self._cloud.set_config_value("decimate", 1)
            self._cloud.set_coordinate_system(sdk.OBCoordinateSystemType.RIGHT_HAND)
            self.pipeline.start(config)
            self._started = True
            self.metadata = {
                "source": "Orbbec Gemini 2", "device_name": name,
                "firmware": _optional_call(info, "get_firmware_version"),
                "connection": _optional_call(info, "get_connection_type"),
                "sdk_version": _optional_call(sdk, "get_version"),
                "color_profile": _profile_info(color), "depth_profile": _profile_info(depth),
                "coordinate_frame": "color optical: +X right, +Y down, +Z forward",
                "units": "metres", "alignment": "SDK software D2C with target distortion",
                "additional_depth_filters": [],
                "warmup_frames_configured": self.warmup_frames,
                "warmup_frames_discarded": 0,
                "warmup_method": "discard initial complete RGB-D frames; no smoothing",
            }
            return self
        except Exception as exc:
            self.close()
            if isinstance(exc, CameraError):
                raise
            raise CameraError(
                "Could not start Gemini 2. Close other camera applications and check USB 3, "
                f"SDK v2 and firmware compatibility. Original error: {exc}"
            ) from exc

    def read(self, timeout_ms: int = 1000) -> FrameBundle | None:
        if not self._started:
            raise CameraError("Camera has not been started.")
        try:
            frames = self.pipeline.wait_for_frames(timeout_ms)
            if frames is None:
                return None
            # Initial RGB auto-exposure can be saturated. Count only complete
            # source frame sets, not wait timeouts, and never average their data.
            if frames.get_color_frame() is None or frames.get_depth_frame() is None:
                return None
            if self._warmup_remaining > 0:
                self._warmup_remaining -= 1
                self._warmup_discarded += 1
                self.metadata["warmup_frames_discarded"] = self._warmup_discarded
                return None
            aligned = self._align.process(frames)
            if aligned is None:
                return None
            aligned = aligned.as_frame_set()
            color, depth = aligned.get_color_frame(), aligned.get_depth_frame()
            if color is None or depth is None:
                return None
            height, width = color.get_height(), color.get_width()
            if (depth.get_height(), depth.get_width()) != (height, width):
                raise CameraError("D2C output size does not match RGB. Refusing to resize depth as a substitute for alignment.")
            points_frame = self._cloud.process(depth)
            if points_frame is None:
                return None
            points_frame = points_frame.as_points_frame()
            points = _organized_points(points_frame, height, width)
            if self._intrinsics is None:
                profile = depth.get_stream_profile().as_video_stream_profile()
                self._intrinsics = _camera_model(profile)
                self._projector = _sdk_projector(self._sdk, profile)
            metadata = dict(self.metadata)
            metadata.update({
                "color_timestamp_ms": float(color.get_timestamp()),
                "depth_timestamp_ms": float(depth.get_timestamp()),
                "depth_scale_mm": float(depth.get_depth_scale()),
                "point_scale_mm": float(points_frame.get_position_value_scale()),
                "color_frame_index": int(color.get_index()),
                "warmup_frames_configured": self.warmup_frames,
                "warmup_frames_discarded": self._warmup_discarded,
            })
            return FrameBundle(_color_bgr(color, self._sdk), points,
                               points[:, :, 2].copy(), dict(self._intrinsics),
                               metadata, self._projector)
        except Exception as exc:
            if isinstance(exc, CameraError):
                raise
            raise CameraError(f"Gemini 2 capture failed. Check the cable and close other camera programs. {exc}") from exc

    def close(self):
        if self.pipeline is not None:
            try:
                self.pipeline.stop()
            except Exception:
                pass
        self.pipeline = None
        self.context = None
        self._started = False
        self._intrinsics = None
        self._projector = None
        self._align = None
        self._cloud = None
        self._warmup_remaining = self.warmup_frames
        self._warmup_discarded = 0
        if self.metadata:
            self.metadata["warmup_frames_discarded"] = 0

    @property
    def warming_up(self) -> bool:
        """Whether complete source frames are still being discarded."""
        return self._started and self._warmup_remaining > 0

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, traceback):
        self.close()
