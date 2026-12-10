"""Pixel correspondence/units tests, including the actual SDK without hardware."""
import importlib.util
import unittest
from types import SimpleNamespace

import numpy as np

from gemini_surface_probe.camera import (
    CameraError, CameraSource, FrameBundle, _camera_model, _choose_profiles, _color_bgr,
    _organized_points, _sdk_projector, _is_supported_device_name, project_points,
)


class FakePoints:
    def __init__(self, array, scale):
        self.array = np.asarray(array, dtype=np.float32)
        self.scale = scale

    def get_data(self):
        return self.array.tobytes()

    def get_position_value_scale(self):
        return self.scale


class CameraMappingTests(unittest.TestCase):
    def test_warmup_ignores_timeouts_and_incomplete_frames(self):
        complete = SimpleNamespace(get_color_frame=lambda: object(),
                                   get_depth_frame=lambda: object())
        incomplete = SimpleNamespace(get_color_frame=lambda: object(),
                                     get_depth_frame=lambda: None)
        sequence = iter([None, incomplete] + [complete] * 31)
        aligned = []
        source = CameraSource(warmup_frames=30)
        source._started = True
        source.pipeline = SimpleNamespace(wait_for_frames=lambda timeout: next(sequence),
                                          stop=lambda: None)
        source._align = SimpleNamespace(process=lambda frames: aligned.append(frames))
        for _ in range(32):
            self.assertIsNone(source.read(timeout_ms=100))
        self.assertEqual(source._warmup_discarded, 30)
        self.assertEqual(source.metadata["warmup_frames_discarded"], 30)
        self.assertFalse(source.warming_up)
        self.assertEqual(aligned, [])
        source.read(timeout_ms=100)
        self.assertEqual(len(aligned), 1)
        source.close()
        self.assertEqual(source._warmup_discarded, 0)
        self.assertEqual(source._warmup_remaining, 30)
        self.assertEqual(source.metadata["warmup_frames_discarded"], 0)

    def test_invalid_warmup_is_rejected(self):
        for value in (-1, 1.5, "30"):
            with self.assertRaises(ValueError):
                CameraSource(warmup_frames=value)

    def test_actual_sdk_name_and_spaced_gemini2_names_are_accepted(self):
        for name in ("Orbbec Gemini2", "Gemini2", "Gemini 2", "Orbbec Gemini 2",
                     "Orbbec Gemini2 L", "Gemini 2 L", "ORBBEC GEMINI2"):
            with self.subTest(name=name):
                self.assertTrue(_is_supported_device_name(name))

    def test_other_models_and_xl_are_rejected(self):
        for name in ("Orbbec Gemini2XL", "Gemini 2 XL", "Orbbec Gemini 210",
                     "Gemini 215", "Gemini 335", "Femto Bolt", "Gemini2 Unknown"):
            with self.subTest(name=name):
                self.assertFalse(_is_supported_device_name(name))

    def test_point_scale_is_used_exactly_once_and_holes_stay_in_place(self):
        raw = [[[100, -200, 10000], [0, 0, 0]], [[200, 300, 20000], [1, 2, -1]]]
        points = _organized_points(FakePoints(raw, 0.1), 2, 2)
        np.testing.assert_allclose(points[0, 0], [0.01, -0.02, 1])
        np.testing.assert_allclose(points[1, 0], [0.02, 0.03, 2])
        self.assertTrue(np.all(np.isnan(points[0, 1])))
        self.assertTrue(np.all(np.isnan(points[1, 1])))

    def test_compacted_cloud_is_rejected(self):
        with self.assertRaisesRegex(CameraError, "not organized"):
            _organized_points(FakePoints([[0, 0, 1000]], 1), 2, 2)

    def test_invalid_scale_is_rejected(self):
        for scale in (0, -1, float("nan")):
            with self.assertRaises(CameraError):
                _organized_points(FakePoints([[[0, 0, 1000]]], scale), 1, 1)

    def test_projection_axes_and_behind_camera(self):
        model = dict(fx=200., fy=300., cx=100., cy=90.)
        uv = project_points([[0, 0, 1], [.1, .1, 1], [0, 0, -1]], model)
        np.testing.assert_allclose(uv[:2], [[100, 90], [120, 120]])
        self.assertTrue(np.all(np.isnan(uv[2])))

    def test_unimplemented_replay_model_does_not_silently_ignore_distortion(self):
        model = dict(fx=100., fy=100., cx=0., cy=0., distortion=[.1, 0, 0, 0, 0],
                     distortion_model="INVERSE_BROWN_CONRADY")
        with self.assertRaises(CameraError):
            project_points([[.1, 0, 1]], model)

    def test_bgr_frame_is_not_channel_swapped(self):
        formats = SimpleNamespace(RGB=1, BGR=2, MJPG=3, YUYV=4, UYVY=5)
        image = np.array([[[11, 22, 33]]], dtype=np.uint8)
        frame = SimpleNamespace(get_width=lambda: 1, get_height=lambda: 1,
                                get_data=lambda: image, get_format=lambda: 2)
        np.testing.assert_array_equal(_color_bgr(frame, SimpleNamespace(OBFormat=formats)), image)


@unittest.skipUnless(importlib.util.find_spec("pyorbbecsdk"), "Orbbec SDK not installed")
class NativeSDKCalibrationTests(unittest.TestCase):
    def test_native_d2c_capture_has_rgb_pixel_correspondence(self):
        import pyorbbecsdk as sdk

        def frame_with_model(frame_type, fmt, width, height, fx, fy, k1):
            frame = sdk.Frame.create_video_frame(frame_type, fmt, width, height)
            profile = frame.get_stream_profile().as_video_stream_profile()
            intr = sdk.OBCameraIntrinsic()
            intr.width, intr.height = width, height
            intr.fx, intr.fy, intr.cx, intr.cy = fx, fy, (width - 1) / 2, (height - 1) / 2
            profile.set_intrinsic(intr)
            dist = sdk.OBCameraDistortion()
            for name in ("k1", "k2", "p1", "p2", "k3", "k4", "k5", "k6"):
                setattr(dist, name, 0.)
            dist.k1 = k1
            dist.model = sdk.OBCameraDistortionModel.BROWN_CONRADY
            profile.set_distortion(dist)
            return frame, profile

        depth, dp = frame_with_model(sdk.OBFrameType.DEPTH_FRAME, sdk.OBFormat.Y16,
                                     64, 48, 60., 61., 0.)
        depth = depth.as_depth_frame()
        depth.set_value_scale(0.1)
        depth.update_data(np.full(64 * 48, 10000, dtype=np.uint16).view(np.uint8))
        color, cp = frame_with_model(sdk.OBFrameType.COLOR_FRAME, sdk.OBFormat.RGB,
                                     32, 24, 30., 31., 0.08)
        color.update_data(np.full(32 * 24 * 3, 100, dtype=np.uint8))
        extr = sdk.OBExtrinsic()
        extr.rot = np.eye(3, dtype=np.float32)
        extr.transform = np.array([20., 0., 0.], dtype=np.float32)
        dp.bind_extrinsic_to(cp, extr)
        frames = sdk.Frame.create_frame_set()
        frames.push_frame(depth)
        frames.push_frame(color)
        source = CameraSource(warmup_frames=0)
        source._sdk = sdk
        source._started = True
        source.pipeline = SimpleNamespace(wait_for_frames=lambda timeout: frames)
        source._align = sdk.AlignFilter(sdk.OBStreamType.COLOR_STREAM)
        source._align.set_config_value("TargetDistortion", 1)
        source._align.set_config_value("MatchTargetRes", 1)
        source._align.set_config_value("GapFillCopy", 0)
        source._cloud = sdk.PointCloudFilter()
        source._cloud.set_create_point_format(sdk.OBFormat.POINT)
        source._cloud.set_coordinate_system(sdk.OBCoordinateSystemType.RIGHT_HAND)
        bundle = source.read()
        self.assertEqual(bundle.color_bgr.shape, (24, 32, 3))
        self.assertEqual(bundle.points_m.shape, (24, 32, 3))
        ys, xs = np.where(np.isfinite(bundle.depth_m))
        self.assertGreater(len(xs), 300)
        samples = np.linspace(0, len(xs) - 1, 20).astype(int)
        expected = np.column_stack((xs[samples], ys[samples]))
        xyz = bundle.points_m[ys[samples], xs[samples]]
        np.testing.assert_allclose(xyz[:, 2], 1., atol=1e-5)
        np.testing.assert_allclose(bundle.project(xyz), expected, atol=0.05)

    def test_native_pointcloud_scale_and_lens_round_trip(self):
        import pyorbbecsdk as sdk

        width, height = 32, 24
        frame = sdk.Frame.create_video_frame(sdk.OBFrameType.DEPTH_FRAME,
                                             sdk.OBFormat.Y16, width, height).as_depth_frame()
        frame.set_value_scale(0.1)
        raw = np.full((height, width), 10000, dtype=np.uint16)
        raw[0, 0] = 0
        frame.update_data(raw.view(np.uint8).reshape(-1))
        profile = frame.get_stream_profile().as_video_stream_profile()
        intr = sdk.OBCameraIntrinsic()
        intr.width, intr.height = width, height
        intr.fx, intr.fy, intr.cx, intr.cy = 30., 31., 15.5, 11.5
        profile.set_intrinsic(intr)
        dist = sdk.OBCameraDistortion()
        for name in ("k1", "k2", "p1", "p2", "k3", "k4", "k5", "k6"):
            setattr(dist, name, 0.)
        dist.k1 = 0.08
        dist.model = sdk.OBCameraDistortionModel.BROWN_CONRADY
        profile.set_distortion(dist)
        cloud = sdk.PointCloudFilter()
        cloud.set_create_point_format(sdk.OBFormat.POINT)
        cloud.set_coordinate_system(sdk.OBCoordinateSystemType.RIGHT_HAND)
        cloud.set_config_value("outputZeroPoint", 1)
        cloud.set_config_value("decimate", 1)
        result = cloud.process(frame).as_points_frame()
        points = _organized_points(result, height, width)
        self.assertAlmostEqual(float(points[12, 16, 2]), 1.0, places=6)
        self.assertTrue(np.all(np.isnan(points[0, 0])))
        expected_pixels = np.array([[5, 5], [16, 12], [25, 18]])
        sample = points[expected_pixels[:, 1], expected_pixels[:, 0]]
        actual = _sdk_projector(sdk, profile)(sample)
        np.testing.assert_allclose(actual, expected_pixels, atol=0.05)
        np.testing.assert_allclose(project_points(sample, _camera_model(profile)), expected_pixels, atol=0.05)


if __name__ == "__main__":
    unittest.main()
