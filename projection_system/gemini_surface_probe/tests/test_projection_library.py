"""Local slot validation, shared video clocks and decoder ownership; no hardware."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_content import ContentError
from projection_library import load_media_library, MediaLibraryError, MultiContentManager


class MediaLibraryTests(unittest.TestCase):
    def test_relative_unicode_paths_and_all_eight_slots(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            media = root / '공유 영상.png'
            media.touch()
            library = root / 'library.json'
            library.write_text(json.dumps({'version': 1, 'slots': {key: media.name for key in 'ABCDEFGH'}}), encoding='utf-8')
            self.assertEqual(load_media_library(library), {key: media.resolve() for key in 'ABCDEFGH'})
            self.assertEqual(load_media_library(None), {})

    def test_schema_missing_files_directories_urls_and_unc_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            good = root / 'good.png'
            good.touch()
            library = root / 'library.json'
            invalid = [[], {}, {'version': True, 'slots': {}}, {'version': 2, 'slots': {}},
                       {'version': 1, 'slots': []}, {'version': 1, 'slots': {}, 'extra': 1}]
            for value in ('', 'missing.mp4', str(root), 'https://host/video.mp4', 'file:///C:/video.mp4',
                          r'\\server\share\clip.mp4', '//server/share/clip.mp4',
                          r'\\?\UNC\server\clip.mp4', 'rtsp:camera', r'C:relative.mp4', None, 12, []):
                invalid.append({'version': 1, 'slots': {'A': value}})
            for key in ('a', 'I', 'AA', 'https://host'):
                invalid.append({'version': 1, 'slots': {key: str(good)}})
            for data in invalid:
                with self.subTest(data=data):
                    library.write_text(json.dumps(data), encoding='utf-8')
                    with self.assertRaises(MediaLibraryError):
                        load_media_library(library)

    def test_duplicate_keys_invalid_json_and_large_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'library.json'
            for data in ('{"version":1,"version":1,"slots":{}}',
                         '{"version":1,"slots":{"A":"x","A":"y"}}', '{', ' ' * 65537):
                with self.subTest(data=data[:50]):
                    path.write_text(data, encoding='utf-8')
                    with self.assertRaises(MediaLibraryError):
                        load_media_library(path)

    def test_nonlocal_library_path_is_rejected_before_filesystem_resolution(self):
        with patch('projection_library.Path.resolve') as resolve:
            for path in ('https://host/library.json', r'\\host\share\library.json', 'file:C:/library.json'):
                with self.subTest(path=path), self.assertRaises(MediaLibraryError):
                    load_media_library(path)
            resolve.assert_not_called()


class MultiPlaybackTests(unittest.TestCase):
    def make_clip(self, path, fps, colors):
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps, (32, 24))
        self.assertTrue(writer.isOpened(), 'Local MJPG writer must be available.')
        try:
            for rgb in colors:
                writer.write(np.full((24, 32, 3), rgb[::-1], np.uint8))
        finally:
            writer.release()

    def test_two_videos_keep_individual_fps_duration_and_a_common_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            first, second = Path(folder) / 'a.avi', Path(folder) / 'b.avi'
            a_colors = ([240, 0, 0], [0, 230, 0], [0, 0, 220], [180, 180, 180])
            b_colors = ([220, 100, 0], [100, 0, 220], [0, 200, 180])
            self.make_clip(first, 2., a_colors)
            self.make_clip(second, 4., b_colors)
            with MultiContentManager({'A': first, 'B': second}) as manager:
                frames = manager.frames(['A'], now=100.)
                self.assertEqual(set(frames), {'A'})
                np.testing.assert_allclose(frames['A'][10, 10], a_colors[0], atol=4)
                self.assertEqual(manager._sources[second.resolve()]._index, 0)
                # B is selected later, but joins the same elapsed timeline.
                frames = manager.frames(['A', 'B'], now=100.6)
                np.testing.assert_allclose(frames['A'][10, 10], a_colors[1], atol=4)
                np.testing.assert_allclose(frames['B'][10, 10], b_colors[2], atol=4)
                frames = manager.frames(['A', 'B'], now=101.1)
                np.testing.assert_allclose(frames['A'][10, 10], a_colors[2], atol=4)
                np.testing.assert_allclose(frames['B'][10, 10], b_colors[1], atol=4)
                frames = manager.frames(['A', 'B'], now=102.1)
                np.testing.assert_allclose(frames['A'][10, 10], a_colors[0], atol=4)
                np.testing.assert_allclose(frames['B'][10, 10], b_colors[2], atol=4)
                sources = list(manager._sources.values())
            self.assertTrue(all(source._capture is None and source._closed for source in sources))

    def test_reused_slots_and_default_share_one_decoder_and_frame_per_tick(self):
        with tempfile.TemporaryDirectory() as folder:
            first, inactive = Path(folder) / 'a.png', Path(folder) / 'inactive.png'
            first.touch(); inactive.touch()
            a, c = Mock(), Mock()
            a.frame.return_value = np.ones((3, 3, 3), np.uint8)
            c.frame.return_value = np.zeros((3, 3, 3), np.uint8)
            with patch('projection_library.ProjectionContent', side_effect=[a, c]) as factory:
                with MultiContentManager({'A': first, 'B': first, 'C': inactive}, first) as manager:
                    self.assertEqual(factory.call_count, 2)
                    a.frame.reset_mock(); c.frame.reset_mock()
                    frames = manager.frames(['A', 'A', 'B'], now=10.)
                    default = manager.default_frame(now=10.)
                    a.frame.assert_called_once_with(now=0.)
                    c.frame.assert_not_called()
                    self.assertIs(frames['A'], frames['B'])
                    self.assertIs(frames['A'], default)
                    self.assertEqual(manager.frames([], now=11.), {})
                    self.assertEqual(a.frame.call_count, 1)
                a.close.assert_called_once(); c.close.assert_called_once()

    def test_unknown_id_is_black_and_never_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'a.png'; source.touch()
            decoder = Mock()
            with patch('projection_library.ProjectionContent', return_value=decoder):
                with MultiContentManager({'A': source}, source) as manager:
                    decoder.frame.reset_mock()
                    self.assertEqual(manager.frames(['H'], now=10.), {'H': None})
                    self.assertIn('No local media', manager.errors['H'])
                    decoder.frame.assert_not_called()
                    self.assertEqual(manager.frames([], now=11.), {})
                    self.assertEqual(manager.errors, {})

    def test_partial_preflight_failure_closes_already_open_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b = Path(folder) / 'a.png', Path(folder) / 'b.png'
            a.touch(); b.touch()
            decoder = Mock()
            with patch('projection_library.ProjectionContent', side_effect=[decoder, ContentError('bad clip')]):
                with self.assertRaisesRegex(ContentError, 'bad clip'):
                    MultiContentManager({'A': a, 'B': b})
            decoder.close.assert_called_once()

    def test_runtime_decode_failure_blacks_only_failed_source_and_stops_retrying(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b = Path(folder) / 'a.png', Path(folder) / 'b.png'
            a.touch(); b.touch()
            broken, working = Mock(), Mock()
            broken.frame.side_effect = [np.ones((2, 2, 3), np.uint8), ContentError('frame unreadable')]
            working.frame.return_value = np.ones((2, 2, 3), np.uint8)
            with patch('projection_library.ProjectionContent', side_effect=[broken, working]):
                with MultiContentManager({'A': a, 'B': b}) as manager:
                    first = manager.frames(['A', 'B'], now=10.)
                    self.assertIsNone(first['A']); self.assertTrue(first['B'].any())
                    self.assertEqual(manager.errors['A'], 'frame unreadable')
                    second = manager.frames(['A', 'B'], now=11.)
                    self.assertIsNone(second['A']); self.assertTrue(second['B'].any())
                    self.assertEqual(broken.frame.call_count, 2)
                self.assertTrue(broken.close.called); working.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
