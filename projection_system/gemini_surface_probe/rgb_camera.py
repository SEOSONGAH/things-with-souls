"""Color-only Gemini 2 acquisition for the RGB silhouette prototype.

This module deliberately has no depth, infrared, alignment, point-cloud or
geometry dependency. Config starts with all streams disabled and enables one
advertised COLOR profile. The SDK is imported lazily for image/demo use.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

import numpy as np


class CameraError(RuntimeError):
    """A camera error that can be shown without a Python traceback."""


@dataclass
class RGBFrame:
    color_bgr: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)


def _load_sdk():
    try:
        sdk = import_module("pyorbbecsdk")
    except (ImportError, OSError) as exc:
        raise CameraError(
            "Orbbec SDK could not load. Run setup.ps1 and use .venv-gemini "
            f"(pyorbbecsdk2). Original error: {exc}"
        ) from exc
    if not hasattr(sdk.Config, "disable_all_stream"):
        raise CameraError("Use the supported Orbbec SDK v2 / pyorbbecsdk2 package.")
    return sdk


def _optional_call(obj, method: str, default=None):
    try:
        return getattr(obj, method)()
    except Exception:
        return default


def _is_supported_device_name(name: str) -> bool:
    compact = "".join(str(name).lower().split())
    if compact.startswith("orbbec"):
        compact = compact[len("orbbec"):]
    return compact in ("gemini2", "gemini2l")


def list_devices() -> list[dict[str, Any]]:
    """List connected devices without starting a stream."""
    sdk = _load_sdk()
    try:
        context = sdk.Context()
        devices = context.query_devices()
        return [{"index": i, "name": devices.get_device_name_by_index(i),
                 "serial": devices.get_device_serial_number_by_index(i),
                 "connection": devices.get_device_connection_type_by_index(i)}
                for i in range(devices.get_count())]
    except Exception as exc:
        raise CameraError(f"Could not enumerate cameras. Check USB and close other camera apps. {exc}") from exc


def _choose_color_profile(pipeline, sdk, width: int, fps: int):
    profiles = pipeline.get_stream_profile_list(sdk.OBSensorType.COLOR_SENSOR)
    supported = (sdk.OBFormat.RGB, sdk.OBFormat.BGR, sdk.OBFormat.MJPG,
                 sdk.OBFormat.YUYV, sdk.OBFormat.UYVY)
    candidates = []
    for index in range(profiles.get_count()):
        profile = profiles.get_stream_profile_by_index(index).as_video_stream_profile()
        if (profile.get_format() in supported and 320 <= profile.get_width() <= 1920
                and 0 < profile.get_fps() <= 30):
            candidates.append(profile)
    if not candidates:
        raise CameraError("No supported color profile found. Check USB 3 and SDK/firmware compatibility.")
    return min(candidates, key=lambda p: (
        abs(p.get_fps() - fps), abs(p.get_width() - width),
        supported.index(p.get_format()), abs(p.get_height() / p.get_width() - 0.75),
    ))


def _color_bgr(frame, sdk) -> np.ndarray:
    """Own the returned buffer so a frozen frame cannot change underneath it."""
    import cv2

    width, height, fmt = frame.get_width(), frame.get_height(), frame.get_format()
    data = np.frombuffer(frame.get_data(), dtype=np.uint8)
    if fmt == sdk.OBFormat.MJPG:
        image = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (height, width):
            raise CameraError("Could not decode the color MJPG frame.")
        return image
    if fmt in (sdk.OBFormat.RGB, sdk.OBFormat.BGR):
        channels = 3
    elif fmt in (sdk.OBFormat.YUYV, sdk.OBFormat.UYVY):
        channels = 2
    else:
        raise CameraError(f"Unsupported color format {fmt}; no alternate sensor is used.")
    if data.size != width * height * channels:
        raise CameraError("Unexpected color buffer size; refusing to reshape padded/truncated data.")
    image = data.reshape(height, width, channels)
    if fmt == sdk.OBFormat.RGB:
        return cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    if fmt == sdk.OBFormat.BGR:
        return image.copy()
    if fmt == sdk.OBFormat.YUYV:
        return cv2.cvtColor(image, cv2.COLOR_YUV2BGR_YUY2)
    return cv2.cvtColor(image, cv2.COLOR_YUV2BGR_UYVY)


class RGBSource:
    """A single color stream. No depth/IR stream is enabled or read."""

    def __init__(self, device_index: int = 0, width: int = 640, fps: int = 30,
                 warmup_frames: int = 30):
        if not isinstance(warmup_frames, int) or warmup_frames < 0:
            raise ValueError("warmup_frames must be a non-negative integer")
        if device_index < 0 or width < 160 or not 1 <= fps <= 30:
            raise ValueError("Use a nonnegative device index, width >=160 and fps in [1,30].")
        self.device_index, self.width, self.fps = device_index, width, fps
        self.warmup_frames = warmup_frames
        self._warmup_remaining = warmup_frames
        self._warmup_discarded = 0
        self.context = None
        self.pipeline = None
        self._sdk = None
        self._started = False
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
                raise CameraError("No Orbbec camera found. Connect Gemini 2 to USB 3 and close other camera apps.")
            if not 0 <= self.device_index < count:
                raise CameraError(f"Device index {self.device_index} unavailable; found {count}. Use --list-devices.")
            device = devices.get_device_by_index(self.device_index)
            info = device.get_device_info()
            name = info.get_name()
            if not _is_supported_device_name(name):
                raise CameraError(f"Selected device {name!r} is not Gemini 2 / Gemini 2 L.")
            self.pipeline = sdk.Pipeline(device)
            color = _choose_color_profile(self.pipeline, sdk, self.width, self.fps)
            config = sdk.Config()
            config.disable_all_stream()
            config.enable_stream(color)
            self.pipeline.start(config)
            self._started = True
            self.metadata = {
                "source": "Orbbec Gemini 2 RGB", "device_name": name,
                "firmware": _optional_call(info, "get_firmware_version"),
                "connection": _optional_call(info, "get_connection_type"),
                "sdk_version": _optional_call(sdk, "get_version"),
                "enabled_streams": ["color"], "depth_used": False,
                "color_profile": {"width": int(color.get_width()), "height": int(color.get_height()),
                                  "fps": int(color.get_fps()), "format": str(color.get_format())},
                "image_coordinates": "u right, v down; pixels in the original color frame",
                "warmup_frames_configured": self.warmup_frames,
                "warmup_frames_discarded": 0,
            }
            return self
        except Exception as exc:
            self.close()
            if isinstance(exc, CameraError):
                raise
            raise CameraError(f"Could not start Gemini 2 color stream. Check USB and close other camera apps. {exc}") from exc

    def read(self, timeout_ms: int = 1000) -> RGBFrame | None:
        if not self._started:
            raise CameraError("Camera has not been started.")
        try:
            frames = self.pipeline.wait_for_frames(timeout_ms)
            if frames is None:
                return None
            color = frames.get_color_frame()
            if color is None:
                return None
            if self._warmup_remaining:
                self._warmup_remaining -= 1
                self._warmup_discarded += 1
                self.metadata["warmup_frames_discarded"] = self._warmup_discarded
                return None
            metadata = dict(self.metadata)
            metadata.update({"color_frame_index": int(color.get_index()),
                             "color_timestamp_ms": float(color.get_timestamp()),
                             "enabled_streams": ["color"], "depth_used": False,
                             "warmup_frames_discarded": self._warmup_discarded})
            return RGBFrame(_color_bgr(color, self._sdk), metadata)
        except Exception as exc:
            if isinstance(exc, CameraError):
                raise
            raise CameraError(f"Gemini 2 RGB capture failed. Check the camera connection. {exc}") from exc

    @property
    def warming_up(self) -> bool:
        return self._started and self._warmup_remaining > 0

    def close(self):
        if self.pipeline is not None:
            try:
                self.pipeline.stop()
            except Exception:
                pass
        self.pipeline = None
        self.context = None
        self._started = False
        self._warmup_remaining = self.warmup_frames
        self._warmup_discarded = 0

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, traceback):
        self.close()
