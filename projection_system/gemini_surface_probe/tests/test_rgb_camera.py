"""RGB-only capture isolation and real SDK color conversion, without hardware."""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from gemini_surface_probe import rgb_camera
from gemini_surface_probe.rgb_camera import CameraError, RGBFrame, RGBSource, _color_bgr


FORMATS = SimpleNamespace(RGB=1, BGR=2, MJPG=3, YUYV=4, UYVY=5)


class Profile:
    def __init__(self, width=640, height=480, fps=30, fmt=1):
        self.width, self.height, self.fps, self.fmt = width, height, fps, fmt
    def as_video_stream_profile(self): return self
    def get_width(self): return self.width
    def get_height(self): return self.height
    def get_fps(self): return self.fps
    def get_format(self): return self.fmt


class ColorFrame:
    def __init__(self, data=None):
        self.data = np.full((2, 3, 3), [10, 20, 30], dtype=np.uint8) if data is None else data
    def get_width(self): return self.data.shape[1]
    def get_height(self): return self.data.shape[0]
    def get_format(self): return FORMATS.RGB
    def get_data(self): return self.data
    def get_index(self): return 123
    def get_timestamp(self): return 456.0


class ColorOnlyFrames:
    def __init__(self, frame): self.frame = frame
    def get_color_frame(self): return self.frame
    def __getattr__(self, name):
        raise AssertionError(f"Unexpected non-color frame access: {name}")


class RGBIsolationTests(unittest.TestCase):
    def test_start_enables_exactly_one_color_stream_and_no_other_sensor(self):
        profile = Profile()
        operations = []
        info = SimpleNamespace(get_name=lambda: "Orbbec Gemini2", get_firmware_version=lambda: "1.4.92")
        device = SimpleNamespace(get_device_info=lambda: info)
        devices = SimpleNamespace(get_count=lambda: 1, get_device_by_index=lambda i: device)
        profiles = SimpleNamespace(get_count=lambda: 1, get_stream_profile_by_index=lambda i: profile)

        class Config:
            def __init__(self): self.enabled = ["default-must-be-cleared"]
            def disable_all_stream(self):
                operations.append("disable_all")
                self.enabled.clear()
            def enable_stream(self, stream):
                operations.append(("enable", stream))
                self.enabled.append(stream)

        class Pipeline:
            def __init__(self, incoming): self.device = incoming
            def get_stream_profile_list(self, sensor):
                operations.append(("profiles", sensor))
                if sensor != "COLOR": raise AssertionError("Requested a non-color sensor")
                return profiles
            def start(self, config):
                self.config = config
                operations.append("start")
            def stop(self): operations.append("stop")
            # No enable_frame_sync/align/pointcloud capability is exposed here.

        sdk = SimpleNamespace(Context=lambda: SimpleNamespace(query_devices=lambda: devices),
                              Pipeline=Pipeline, Config=Config, OBFormat=FORMATS,
                              OBSensorType=SimpleNamespace(COLOR_SENSOR="COLOR"),
                              get_version=lambda: "test")
        with patch.object(rgb_camera, "_load_sdk", return_value=sdk):
            with RGBSource() as source:
                self.assertEqual(source.pipeline.config.enabled, [profile])
                self.assertEqual(source.metadata["enabled_streams"], ["color"])
                self.assertFalse(source.metadata["depth_used"])
                self.assertEqual([op for op in operations if isinstance(op, tuple) and op[0] == "profiles"],
                                 [("profiles", "COLOR")])
                self.assertEqual(operations.count(("enable", profile)), 1)
                self.assertLess(operations.index("disable_all"), operations.index(("enable", profile)))
        self.assertEqual(operations[-1], "stop")

    def test_read_never_requests_depth_and_owns_frozen_color_buffer(self):
        frame = ColorFrame()
        source = RGBSource(warmup_frames=0)
        source._started = True
        source._sdk = SimpleNamespace(OBFormat=FORMATS)
        source.pipeline = SimpleNamespace(wait_for_frames=lambda timeout: ColorOnlyFrames(frame))
        bundle = source.read()
        np.testing.assert_array_equal(bundle.color_bgr[0, 0], [30, 20, 10])
        frame.data[:] = 0
        np.testing.assert_array_equal(bundle.color_bgr[0, 0], [30, 20, 10])
        self.assertEqual(set(bundle.__dataclass_fields__), {"color_bgr", "metadata"})
        self.assertEqual(bundle.metadata["color_frame_index"], 123)
        self.assertEqual(bundle.metadata["enabled_streams"], ["color"])
        self.assertFalse(bundle.metadata["depth_used"])

    def test_warmup_counts_only_available_color_frames(self):
        frame = ColorFrame()
        sequence = iter([None, ColorOnlyFrames(None), ColorOnlyFrames(frame), ColorOnlyFrames(frame), ColorOnlyFrames(frame)])
        source = RGBSource(warmup_frames=2)
        source._started = True
        source._sdk = SimpleNamespace(OBFormat=FORMATS)
        source.pipeline = SimpleNamespace(wait_for_frames=lambda timeout: next(sequence), stop=lambda: None)
        self.assertTrue(source.warming_up)
        for _ in range(4): self.assertIsNone(source.read())
        self.assertFalse(source.warming_up)
        result = source.read()
        self.assertEqual(result.metadata["warmup_frames_discarded"], 2)
        source.close()
        self.assertFalse(source.warming_up)
        self.assertEqual(source._warmup_remaining, 2)

    def test_unsupported_color_buffer_fails_instead_of_falling_back_to_depth(self):
        frame = ColorFrame()
        frame.get_data = lambda: np.zeros(1, dtype=np.uint8)
        with self.assertRaisesRegex(CameraError, "buffer size"):
            _color_bgr(frame, SimpleNamespace(OBFormat=FORMATS))

    def test_unstarted_and_invalid_parameters(self):
        with self.assertRaises(CameraError): RGBSource().read()
        for kwargs in ({"warmup_frames": -1}, {"warmup_frames": 1.5}, {"device_index": -1}, {"fps": 0}):
            with self.assertRaises(ValueError): RGBSource(**kwargs)


@unittest.skipUnless(importlib.util.find_spec("pyorbbecsdk"), "Orbbec SDK not installed")
class NativeRGBTests(unittest.TestCase):
    def test_actual_sdk_color_frame_is_converted_without_depth(self):
        import pyorbbecsdk as sdk
        frame = sdk.Frame.create_video_frame(sdk.OBFrameType.COLOR_FRAME, sdk.OBFormat.RGB, 32, 24)
        image = np.tile(np.array([10, 90, 200], dtype=np.uint8), (24, 32, 1))
        frame.update_data(image.reshape(-1))
        frames = sdk.Frame.create_frame_set()
        frames.push_frame(frame)
        source = RGBSource(warmup_frames=0)
        source._sdk = sdk
        source._started = True
        source.pipeline = SimpleNamespace(wait_for_frames=lambda timeout: frames)
        result = source.read()
        self.assertIsInstance(result, RGBFrame)
        self.assertEqual(result.color_bgr.shape, (24, 32, 3))
        np.testing.assert_array_equal(result.color_bgr[0, 0], [200, 90, 10])
        self.assertFalse(result.metadata["depth_used"])

    def test_native_configuration_has_only_color_profile(self):
        import pyorbbecsdk as sdk
        frame = sdk.Frame.create_video_frame(sdk.OBFrameType.COLOR_FRAME, sdk.OBFormat.RGB, 32, 24)
        config = sdk.Config()
        config.disable_all_stream()
        config.enable_stream(frame.get_stream_profile())
        enabled = config.get_enabled_stream_profile_list()
        self.assertEqual(enabled.get_count(), 1)
        self.assertEqual(enabled.get_stream_profile_by_index(0).get_type(), sdk.OBStreamType.COLOR_STREAM)


if __name__ == "__main__":
    unittest.main()
