"""Camera observation integrity and held-selection isolation, without hardware."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import live_camera_feed as feed
from app import AutoAimUI, _read_live_frame, parse_args
from rgb_camera import RGBFrame
from test_rgbd_app import Detector, plane_frame


class LiveCameraFeedTests(unittest.TestCase):
    def image(self, bgr=(0, 0, 240)):
        return np.full((48, 64, 3), bgr, dtype=np.uint8)

    def publish(self, writer, image=None, clock=100., wall=1000.):
        with patch.object(feed.time, 'monotonic', return_value=clock), patch.object(feed.time, 'time', return_value=wall):
            return writer.publish(self.image() if image is None else image)

    def read(self, folder, wall=1000.):
        with patch.object(feed.time, 'time', return_value=wall):
            return feed.read_observation(folder)

    def test_rgb_dimensions_sequence_and_projection_session_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            session_id = str(uuid.uuid4())
            writer = feed.CameraObservationWriter(Path(directory) / '한글 관찰', session_id=session_id)
            self.assertTrue(self.publish(writer))
            rgb, metadata = self.read(writer.folder)
            self.assertEqual(rgb.shape, (48, 64, 3))
            self.assertEqual(metadata['session_id'], session_id)
            self.assertEqual(metadata['sequence'], 1)
            self.assertEqual(metadata['captured_at'], 1000.)
            self.assertEqual((metadata['width'], metadata['height']), (64, 48))
            np.testing.assert_allclose(rgb[20, 20], (240, 0, 0), atol=2)
            self.assertTrue((writer.folder / 'latest.jpg').is_file())

    def test_rate_limit_does_not_retimestamp_an_old_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            self.assertFalse(self.publish(writer, self.image((240, 0, 0)), clock=100.1, wall=1001.))
            _, metadata = self.read(directory, wall=1001.)
            self.assertEqual(metadata['sequence'], 1)
            self.assertEqual(metadata['captured_at'], 1000.)
            self.assertTrue(self.publish(writer, self.image((240, 0, 0)), clock=100.3, wall=1001.))
            rgb, metadata = self.read(directory, wall=1001.)
            self.assertEqual(metadata['sequence'], 2)
            np.testing.assert_allclose(rgb[0, 0], (0, 0, 240), atol=2)

    def test_missing_stale_future_or_closed_frames_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                self.read(directory)
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            for wall in (1002.01, 995.):
                with self.subTest(wall=wall), self.assertRaises(ValueError):
                    self.read(directory, wall=wall)
            writer.close()
            with self.assertRaises(ValueError):
                self.read(directory)
            with self.assertRaises(ValueError):
                writer.publish(self.image())

    def test_slot_overwrite_without_manifest_commit_is_never_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            metadata = json.loads((writer.folder / 'latest.json').read_text())
            ok, different = cv2.imencode('.jpg', self.image((240, 0, 0)))
            self.assertTrue(ok)
            (writer.folder / metadata['image_file']).write_bytes(different.tobytes())
            with self.assertRaisesRegex(ValueError, '일치하지'):
                self.read(directory)

    def test_manifest_changes_during_read_retry_to_a_matching_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            original_read = feed._read_bytes
            interrupted = False

            def racing_read(path):
                nonlocal interrupted
                result = original_read(path)
                if path.name == 'latest.json' and not interrupted:
                    interrupted = True
                    self.publish(writer, self.image((240, 0, 0)), clock=100.3, wall=1000.)
                return result

            with patch.object(feed, '_read_bytes', racing_read):
                rgb, metadata = self.read(directory)
            self.assertTrue(interrupted)
            self.assertEqual(metadata['sequence'], 2)
            np.testing.assert_allclose(rgb[0, 0], (0, 0, 240), atol=2)

    def test_failed_publication_does_not_commit_a_fresh_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            original_write = feed._atomic_write

            def fail_commit(path, data):
                if path.name == 'latest.json':
                    raise OSError('simulated disk failure')
                return original_write(path, data)

            with patch.object(feed, '_atomic_write', side_effect=fail_commit):
                self.assertFalse(self.publish(writer, self.image((240, 0, 0)), clock=100.3, wall=1001.))
            self.assertEqual(writer.dropped_frames, 1)
            self.assertIn('disk failure', writer.last_error)
            rgb, metadata = self.read(directory, wall=1001.)
            self.assertEqual(metadata['sequence'], 1)
            self.assertEqual(metadata['captured_at'], 1000.)
            np.testing.assert_allclose(rgb[0, 0], (240, 0, 0), atol=2)

    def test_atomic_replace_retries_transient_reader_locks_then_commits(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'latest.json'
            target.write_bytes(b'old')
            original_replace = feed.os.replace
            attempts = 0

            def temporarily_locked(source, destination):
                nonlocal attempts
                attempts += 1
                if attempts < 3:
                    raise PermissionError(13, 'reader temporarily holds file')
                return original_replace(source, destination)

            with patch.object(feed.os, 'replace', side_effect=temporarily_locked), patch.object(feed.time, 'sleep') as sleep:
                feed._atomic_write(target, b'new')
            self.assertEqual(attempts, 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(target.read_bytes(), b'new')
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_persistent_manifest_lock_drops_one_frame_and_next_publish_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            original_replace = feed.os.replace

            def manifest_locked(source, destination):
                if Path(destination).name == 'latest.json':
                    raise PermissionError(13, 'simulated Windows file lock')
                return original_replace(source, destination)

            with patch.object(feed.os, 'replace', side_effect=manifest_locked), patch.object(feed.time, 'sleep'):
                self.assertFalse(self.publish(writer, self.image((240, 0, 0)), clock=100.3, wall=1001.))
            self.assertEqual(writer.sequence, 1)
            self.assertEqual(writer.dropped_frames, 1)
            rgb, metadata = self.read(directory, wall=1001.)
            self.assertEqual(metadata['sequence'], 1)
            np.testing.assert_allclose(rgb[0, 0], (240, 0, 0), atol=2)
            self.assertFalse(self.publish(writer, clock=100.4, wall=1001.), 'Failed attempts are also rate-limited.')
            self.assertTrue(self.publish(writer, self.image((240, 0, 0)), clock=100.6, wall=1001.))
            rgb, metadata = self.read(directory, wall=1001.)
            self.assertEqual(metadata['sequence'], 2)
            self.assertEqual(writer.last_error, '')
            np.testing.assert_allclose(rgb[0, 0], (0, 0, 240), atol=2)

    def test_close_invalidates_session_even_when_manifest_remains_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            with patch.object(feed, '_atomic_write', side_effect=PermissionError(13, 'locked')):
                writer.close()
            self.assertFalse(json.loads((writer.folder / 'latest.json').read_text())['closed'])
            with self.assertRaisesRegex(ValueError, '종료'):
                self.read(directory)
            # The session-specific marker must not block a new camera session.
            replacement = feed.CameraObservationWriter(directory)
            self.publish(replacement)
            _, metadata = self.read(directory)
            self.assertEqual(metadata['session_id'], replacement.session_id)

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing semantics')
    def test_windows_reader_lock_cannot_stop_writer_and_it_recovers_after_handle_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = feed.CameraObservationWriter(directory)
            self.publish(writer)
            target = Path(directory) / 'latest.json'
            original_fdopen = feed.os.fdopen
            test_case = self
            attempts = []

            class InterleavedRead:
                def __init__(self, descriptor, mode):
                    self.stream = original_fdopen(descriptor, mode)

                def __enter__(self):
                    return self

                def read(self):
                    # Some Windows filters deny replacement even with delete
                    # sharing enabled. Either commit or frame drop is valid;
                    # terminating the camera process is never valid.
                    attempts.append(test_case.publish(writer, test_case.image((240, 0, 0)),
                                                      clock=100.3, wall=1001.))
                    return self.stream.read()

                def __exit__(self, *_):
                    self.stream.close()

            with patch.object(feed.os, 'fdopen', side_effect=InterleavedRead):
                observed = json.loads(feed._read_bytes(target))
            self.assertEqual(observed['sequence'], 1)
            self.assertEqual(len(attempts), 1)
            self.assertIsInstance(attempts[0], bool)
            self.assertTrue(self.publish(writer, self.image((240, 0, 0)), clock=100.6, wall=1001.))
            rgb, metadata = self.read(directory, wall=1001.)
            self.assertGreaterEqual(metadata['sequence'], 2)
            np.testing.assert_allclose(rgb[0, 0], (0, 0, 240), atol=2)

    def test_frozen_selection_reads_fresh_camera_but_keeps_frame_masks_and_assignments(self):
        with tempfile.TemporaryDirectory() as directory:
            detector = Detector()
            ui = AutoAimUI(parse_args(['--projection-mode', '--multi-object', '--no-refine']), detector)
            ui.analyze(plane_frame())
            object_id = ui.objects[0].track_id
            ui.hold_object(object_id)
            ui.media_assignments[object_id] = 'plant-expression'
            original_frame, original_targets = ui.frame, ui.targets
            masks = {key: value.copy() for key, value in ui.refined_masks.items()}
            new_image = np.full((120, 160, 3), (0, 0, 240), np.uint8)
            source = Mock(warming_up=False)
            source.read.return_value = RGBFrame(new_image, {'source': 'mock_live_camera'})
            writer = feed.CameraObservationWriter(directory)
            with patch.object(feed.time, 'monotonic', return_value=100.), patch.object(feed.time, 'time', return_value=1000.):
                updated_at = _read_live_frame(source, ui, writer, 99.)
                rgb, metadata = feed.read_observation(directory)
            source.read.assert_called_once_with(timeout_ms=100)
            self.assertEqual(updated_at, 100.)
            self.assertTrue(ui.frozen)
            self.assertIs(ui.frame, original_frame)
            self.assertIs(ui.targets, original_targets)
            self.assertEqual(detector.calls, 1)
            self.assertEqual(ui.selected_ids, {object_id})
            self.assertEqual(ui.media_assignments, {object_id: 'plant-expression'})
            for key, mask in masks.items():
                np.testing.assert_array_equal(ui.refined_masks[key], mask)
            self.assertEqual((metadata['width'], metadata['height']), (160, 120))
            np.testing.assert_allclose(rgb[60, 80], (240, 0, 0), atol=2)

    def test_live_analysis_and_legacy_freeze_behavior_are_unchanged(self):
        detector = Detector()
        ui = AutoAimUI(parse_args(['--no-refine']), detector)
        source = Mock(warming_up=False)
        source.read.return_value = plane_frame()
        observation = Mock()
        _read_live_frame(source, ui, observation, 0.)
        self.assertEqual(detector.calls, 1)
        observation.publish.assert_called_once_with(source.read.return_value.color_bgr)
        source.read.reset_mock()
        ui.frozen = True
        self.assertEqual(_read_live_frame(source, ui, None, 123.), 123.)
        source.read.assert_not_called()

    def test_observer_io_failure_does_not_stop_camera_or_change_held_selection(self):
        detector = Detector()
        ui = AutoAimUI(parse_args(['--no-refine']), detector)
        ui.analyze(plane_frame())
        original_frame = ui.frame
        ui.frozen = True
        source = Mock(warming_up=False)
        source.read.return_value = plane_frame(index=2)
        observation = Mock()
        observation.publish.side_effect = PermissionError(13, 'file lock')
        with patch('sys.stderr'), patch.object(feed.time, 'monotonic', return_value=100.):
            self.assertEqual(_read_live_frame(source, ui, observation, 90.), 100.)
        self.assertIs(ui.frame, original_frame)
        self.assertEqual(detector.calls, 1)
        self.assertTrue(ui.frozen)
        # The next camera read still occurs after the failed observation write.
        with patch('sys.stderr'), patch.object(feed.time, 'monotonic', return_value=101.):
            self.assertEqual(_read_live_frame(source, ui, observation, 100.), 101.)
        self.assertEqual(source.read.call_count, 2)

    def test_observation_option_is_optional_and_rejects_replay_as_live(self):
        self.assertIsNone(parse_args([]).observe_dir)
        self.assertEqual(parse_args(['--observe-dir', 'observation']).observe_dir, Path('observation'))
        with self.assertRaises(SystemExit), patch('sys.stderr'):
            parse_args(['--demo', '--observe-dir', 'observation'])


if __name__ == '__main__':
    unittest.main()
