"""Local media decoding and elapsed-time looping, with no camera or network."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_content import ProjectionContent, ContentError


class LocalContentTests(unittest.TestCase):
    def test_no_file_explicitly_selects_points(self):
        with ProjectionContent() as source:
            self.assertEqual(source.effect, 'points')
            self.assertIsNone(source.frame())

    def test_unicode_png_keeps_rgb_order_alpha_and_independent_returned_arrays(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '테스트 화면.png'
            bgra = np.full((4, 6, 4), [20, 40, 220, 128], np.uint8)
            ok, encoded = cv2.imencode('.png', bgra)
            self.assertTrue(ok)
            encoded.tofile(path)
            with ProjectionContent(path) as source:
                self.assertEqual((source.kind, source.effect), ('image', 'media'))
                frame = source.frame()
                np.testing.assert_array_equal(frame[0, 0], [220, 40, 20, 128])
                frame[:] = 0
                self.assertTrue(source.frame().any())
            with self.assertRaises(ContentError):
                source.frame()

    def test_missing_file_and_network_url_fail_before_any_capture_is_created(self):
        with patch('projection_content.cv2.VideoCapture') as capture:
            for path in ('https://example.com/video.mp4', Path('missing-projection-video.mp4')):
                with self.subTest(path=path), self.assertRaises(ContentError):
                    ProjectionContent(path)
            capture.assert_not_called()

    def test_video_file_loops_by_time_and_preserves_color_order(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '반복 영상.avi'
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 2., (32, 24))
            self.assertTrue(writer.isOpened(), 'Local MJPG writer must be available for this test.')
            try:
                for color in ([0, 0, 240], [0, 230, 0], [220, 0, 0], [190, 190, 190]):
                    writer.write(np.full((24, 32, 3), color, np.uint8))
            finally:
                writer.release()
            with ProjectionContent(path) as source:
                self.assertEqual((source.kind, source.effect, source.frame_count), ('video', 'media', 4))
                np.testing.assert_allclose(source.frame(now=100.)[10, 10], [240, 0, 0], atol=3)
                np.testing.assert_allclose(source.frame(now=100.2)[10, 10], [240, 0, 0], atol=3)
                # A slow render skips directly to frame 2, not merely the next frame.
                np.testing.assert_allclose(source.frame(now=101.1)[10, 10], [0, 0, 220], atol=3)
                np.testing.assert_allclose(source.frame(now=102.1)[10, 10], [240, 0, 0], atol=3)
                np.testing.assert_allclose(source.frame(now=102.6)[10, 10], [0, 230, 0], atol=3)

    def test_invalid_video_timing_releases_decoder_and_rejects_content(self):
        class InvalidVideo:
            released = False
            def isOpened(self): return True
            def get(self, key): return float('nan') if key == cv2.CAP_PROP_FPS else 10.
            def release(self): self.released = True
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'invalid.mp4'
            path.write_bytes(b'not real video')
            decoder = InvalidVideo()
            with patch('projection_content.cv2.VideoCapture', return_value=decoder):
                with self.assertRaisesRegex(ContentError, 'FPS'):
                    ProjectionContent(path)
            self.assertTrue(decoder.released)


if __name__ == '__main__':
    unittest.main()
