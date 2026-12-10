"""Local RGB instance segmentation with full-resolution, hole-preserving masks.

Inference accepts a BGR array only. Model weights must already exist locally;
this module never substitutes a rectangle, requests a manual ROI, or downloads
weights when a model is missing. Supported labels come from the model's stored
vocabulary: detecting cups/books does not imply recognizing every everyday object.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable

import numpy as np


class SegmentationError(RuntimeError):
    """An actionable model/output error suitable for the application UI."""


@dataclass
class DetectedObject:
    mask: np.ndarray
    bbox_xyxy: tuple[float, float, float, float]
    class_id: int
    class_name: str
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        """Export provenance and geometry; the full mask is saved separately."""
        return {
            "class_id": int(self.class_id),
            "class_name": self.class_name,
            "confidence": float(self.confidence),
            "bbox_xyxy": [float(value) for value in self.bbox_xyxy],
            "mask_area_px": int(np.count_nonzero(self.mask)),
            "mask_shape_hw": list(self.mask.shape),
            "coordinate_frame": "original RGB image pixels",
            "depth_used": False,
        }


def _numpy(value) -> np.ndarray:
    """Support native torch tensors and lightweight ndarray test doubles."""
    if hasattr(value, "detach"):
        value = value.detach()
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "numpy"):
        value = value.numpy()
    return np.asarray(value)


def _names_dict(names) -> dict[int, str]:
    if isinstance(names, (tuple, list)):
        names = dict(enumerate(names))
    if not isinstance(names, dict) or not names:
        raise SegmentationError("The model does not provide a valid class-name table.")
    try:
        converted = {int(key): str(value) for key, value in names.items()}
    except (TypeError, ValueError) as exc:
        raise SegmentationError("The model's class-name table is invalid.") from exc
    if any(key < 0 or not value.strip() for key, value in converted.items()):
        raise SegmentationError("The model's class-name table has invalid entries.")
    return converted


class Segmenter:
    """Automatic local instance masks from a pretrained segmentation model.

    ``retina_masks=True`` asks Ultralytics to return masks at the original input
    image resolution. A shape mismatch is an error rather than guessed resizing
    of a potentially letterboxed tensor. The optional ``model`` injection lets
    unit tests exercise output parsing without installing a neural runtime.
    """

    def __init__(self, model_path, confidence: float = 0.35, image_size: int = 640,
                 class_names: Iterable[str] | None = None, device: str = "cpu", *,
                 model=None, exclude_names: Iterable[str] = (
                     "person", "man", "woman", "boy", "girl", "human", "face", "hand", "arm"
                 ),
                 max_detections: int = 30):
        if not np.isfinite(confidence) or not 0 < confidence <= 1:
            raise ValueError("confidence must be finite and in (0, 1]")
        if not isinstance(image_size, int) or image_size < 32 or image_size % 32:
            raise ValueError("image_size must be a positive multiple of 32")
        if not isinstance(max_detections, int) or max_detections < 1:
            raise ValueError("max_detections must be a positive integer")
        if not isinstance(device, str) or not device.strip():
            raise ValueError("device must identify a local inference device, e.g. cpu")
        if isinstance(class_names, str):
            class_names = [part.strip() for part in class_names.split(",") if part.strip()]
        if isinstance(exclude_names, str):
            exclude_names = [exclude_names]
        self.model_path = Path(model_path).expanduser().resolve()
        self.confidence = float(confidence)
        self.image_size = image_size
        self.device = device
        self.max_detections = max_detections
        self.last_inference_ms = 0.0
        self.last_model_speed_ms: dict[str, float] = {}

        if model is None:
            if not self.model_path.is_file():
                raise SegmentationError(
                    f"Segmentation model not found: {self.model_path}. "
                    "Run the model setup step in README.md first. No model is downloaded during inference."
                )
            # Keep Ultralytics configuration inside this project, not the TTS or
            # global Python environment. Downloading model weights is a setup task.
            os.environ.setdefault("YOLO_CONFIG_DIR", str(Path(__file__).parent / ".ultralytics"))
            try:
                from ultralytics import YOLO, YOLOE, settings
                settings.update({"sync": False})
                model_class = YOLOE if "yoloe" in self.model_path.stem.casefold() else YOLO
                # Prompt-free YOLOE weights carry their own vocabulary. Do not
                # set_classes(): that would change the model's automatic task.
                model = model_class(str(self.model_path), task="segment")
            except ImportError as exc:
                raise SegmentationError(
                    "Automatic segmentation dependencies are missing. Run the model setup step in README.md."
                ) from exc
            except Exception as exc:
                raise SegmentationError(f"Could not load local segmentation model: {exc}") from exc
        if getattr(model, "task", "segment") not in (None, "segment"):
            raise SegmentationError("Use an instance-segmentation model (for example yolo11n-seg.pt).")
        self.model = model
        self.names = _names_dict(model.names)
        normalized = {name.casefold(): key for key, name in self.names.items()}
        excluded = {str(name).casefold() for name in exclude_names}
        if class_names is None:
            requested = set(self.names)
        else:
            requested_names = {str(name).strip().casefold() for name in class_names}
            unknown = requested_names - set(normalized)
            if unknown:
                raise ValueError("Classes not supported by this model: " + ", ".join(sorted(unknown)))
            requested = {normalized[name] for name in requested_names}
        self.allowed_class_ids = sorted(key for key in requested if self.names[key].casefold() not in excluded)
        if not self.allowed_class_ids:
            raise ValueError("No object classes remain after applying the class filter.")
        digest = None
        if self.model_path.is_file():
            with self.model_path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        self.model_info = {
            "model_path": str(self.model_path), "model_sha256": digest,
            "task": "instance_segmentation", "device": self.device,
            "confidence_threshold": self.confidence, "image_size": self.image_size,
            "class_names": dict(self.names),
            "included_classes": [self.names[key] for key in self.allowed_class_ids],
            "excluded_classes": sorted(excluded), "max_detections": max_detections,
            "mask_resolution": "original input image", "retina_masks": True,
            "depth_used": False, "inference_location": "local",
        }

    def predict(self, color_bgr: np.ndarray) -> list[DetectedObject]:
        """Return current-frame instances only; an empty result stays empty."""
        image = np.asarray(color_bgr)
        if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
            raise ValueError("color_bgr must be a uint8 H x W x 3 RGB-camera image")
        if image.shape[0] < 2 or image.shape[1] < 2:
            raise ValueError("The input image is too small")
        self.last_model_speed_ms = {}
        started = perf_counter()
        try:
            results = self.model.predict(
                source=np.ascontiguousarray(image), conf=self.confidence,
                imgsz=self.image_size, device=self.device, classes=self.allowed_class_ids,
                retina_masks=True, max_det=self.max_detections,
                stream=False, save=False, show=False, verbose=False,
            )
        except Exception as exc:
            raise SegmentationError(f"Local RGB inference failed: {exc}") from exc
        finally:
            self.last_inference_ms = (perf_counter() - started) * 1000.0
        if results is None or len(results) != 1:
            raise SegmentationError("Expected exactly one segmentation result for one input image.")
        result = results[0]
        original_shape = tuple(getattr(result, "orig_shape", image.shape[:2]))
        if original_shape != image.shape[:2]:
            raise SegmentationError("Model result does not correspond to the submitted RGB image size.")
        speed = getattr(result, "speed", {}) or {}
        self.last_model_speed_ms = {str(key): float(value) for key, value in speed.items()
                                    if value is not None and np.isfinite(value)}
        boxes = getattr(result, "boxes", None)
        masks = getattr(result, "masks", None)
        if boxes is None:
            if masks is None:
                return []
            raise SegmentationError("Model returned masks without matching object boxes.")
        xyxy = _numpy(boxes.xyxy).reshape(-1, 4)
        scores = _numpy(boxes.conf).reshape(-1)
        classes = _numpy(boxes.cls).reshape(-1)
        count = len(xyxy)
        if len(scores) != count or len(classes) != count:
            raise SegmentationError("Model boxes, classes, and scores have inconsistent lengths.")
        if count == 0:
            return []
        if masks is None:
            raise SegmentationError("The model returned boxes without instance masks; use a segmentation model.")
        data = _numpy(masks.data)
        if data.ndim != 3 or data.shape != (count, *image.shape[:2]):
            raise SegmentationError(
                f"Expected {count} masks at RGB resolution {image.shape[:2]}, got {data.shape}. "
                "Refusing to resize an unverified/letterboxed mask; check retina_masks support."
            )
        objects = []
        height, width = image.shape[:2]
        allowed = set(self.allowed_class_ids)
        for index in range(count):
            score, raw_class = float(scores[index]), float(classes[index])
            bounds = xyxy[index].astype(np.float64)
            if not np.isfinite(score) or not np.isfinite(raw_class) or not np.isfinite(bounds).all():
                continue
            class_id = int(raw_class)
            if class_id != raw_class or class_id not in allowed or score < self.confidence:
                continue
            if not 0 <= score <= 1:
                continue
            # Bounds are only metadata/hit-testing helpers. Never replace a mask
            # by its rectangle or fill polygons that may erase interior holes.
            x0, y0, x1, y1 = bounds
            x0, x1 = float(np.clip(x0, 0, width)), float(np.clip(x1, 0, width))
            y0, y1 = float(np.clip(y0, 0, height)), float(np.clip(y1, 0, height))
            if x1 <= x0 or y1 <= y0:
                continue
            mask_values = data[index]
            mask = (np.isfinite(mask_values) & (mask_values > 0.5)).astype(np.uint8) * 255
            if not np.any(mask):
                continue
            objects.append(DetectedObject(mask, (x0, y0, x1, y1), class_id,
                                          self.names[class_id], score))
        return objects
