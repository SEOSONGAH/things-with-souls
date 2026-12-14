"""No window, network connection, camera or sound device needed."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import robot_frames
from robot_bridge import Clip, RobotBridge
from scenario_console import FRAME_PERIOD, next_frame_tick


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(robot_frames, 'FRAME_DIR', self.root))

    def cached_clip(self, loop=False):
        path = self.root / '장면.mp4'
        path.write_bytes(b'fixture')
        cached = robot_frames.frame_path(path, 4)
        np.save(cached, np.stack([np.full((4, 4, 3), n, np.uint8) for n in range(4)]))
        cached.with_suffix('.fps').write_text('24', encoding='ascii')
        with patch('robot_bridge.cv2.VideoCapture', side_effect=AssertionError('Decoder started')):
            clip = Clip(path, loop, 4)
        self.addCleanup(clip.close)
        return clip

    def test_mapped_frames_skip_ahead_without_decoding_or_filtering(self):
        clip = self.cached_clip()
        self.assertIsInstance(clip.frames, np.memmap)
        for n in [0, 2, 3]:
            clip.elapsed = lambda: n / 24
            self.assertTrue((clip.frame() == n).all())
        clip.elapsed = lambda: 4 / 24
        clip.frame()
        self.assertTrue(clip.done)

    def test_cached_loop_keeps_phase_after_pause_and_multi_loop_delay(self):
        clip = self.cached_clip(loop=True)
        start = clip.t0
        with patch('robot_bridge.time.perf_counter', return_value=start + 1/24):
            clip.pause()
        with patch('robot_bridge.time.perf_counter', return_value=start + 1 + 1/24):
            self.assertTrue((clip.frame() == 1).all())
            clip.resume()
        with patch('robot_bridge.time.perf_counter', return_value=start + 1 + 10/24):
            self.assertTrue((clip.frame() == 2).all())
            self.assertAlmostEqual(clip.elapsed(), 2/24)

    def test_replaced_media_bypasses_old_cache(self):
        self.cached_clip()
        path = self.root / '장면.mp4'
        path.write_bytes(b'new video contents')
        self.assertIsNone(robot_frames.prepared_frames(path, 4))

    def test_new_image_retains_blue_pixels_and_holds(self):
        path = self.root / '교체.png'
        blue = np.full((4, 4, 3), [254, 126, 60], dtype=np.uint8)
        path.write_bytes(cv2.imencode('.png', blue)[1].tobytes())
        clip = Clip(path, False, 4)
        self.addCleanup(clip.close)
        clip.elapsed = lambda: 23.
        np.testing.assert_array_equal(clip.frame(), blue[..., ::-1])
        self.assertFalse(clip.done)

    def test_plant_wakes_after_movie_and_resets_on_scene_selection(self):
        with patch('robot_bridge.socket.socket'), patch.object(RobotBridge, '_load_scene'):
            bridge = RobotBridge(size=4)
        bridge.sock = None
        self.addCleanup(bridge.close)
        idle = self.cached_clip(loop=True)
        idle.elapsed = lambda: 1 / 24
        bridge.idle = dict(plant=idle, calendar=None, clock=None, tumbler=None)
        self.assertFalse(bridge.apply({})['plant'].any())
        with patch('robot_bridge.Audio'):
            bridge.handle(dict(type='video', action='play', path=str(self.root / '장면.mp4'), obj='pot'))
        bridge.stop()
        self.assertTrue(bridge.apply({})['plant'].any())
        bridge.handle(dict(type='scene', scene=1))
        self.assertFalse(bridge.apply({})['plant'].any())

    def test_rendering_time_is_inside_the_24fps_budget(self):
        at, delay = next_frame_tick(1., 1.030)
        self.assertAlmostEqual(at, 1. + FRAME_PERIOD)
        self.assertEqual(delay, 12)
        late, delay = next_frame_tick(at, 1.3)
        self.assertEqual(delay, 1)
        self.assertEqual(late, 1.3)
