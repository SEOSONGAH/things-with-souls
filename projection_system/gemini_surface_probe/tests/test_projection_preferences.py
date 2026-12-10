"""Persistence applies only to the GUI and never silently replaces bad media."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_preferences import (ContentSelection, load_preferences, save_preferences,
                                    selection_slots, write_media_library, read_media_library)
from projector_test import (build_recognition_command, content_title, initial_content_settings,
                            parse_args, projection_stage_guide)


class ContentPreferencesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.project = self.folder / 'project'
        self.project.mkdir()
        self.path = self.project / 'projection_preferences.json'
        self.media = self.project / 'media' / '눈.png'
        self.media.parent.mkdir()
        ok, encoded = cv2.imencode('.png', np.full((8, 8, 3), 170, np.uint8))
        self.assertTrue(ok)
        encoded.tofile(str(self.media))

    def test_absent_preferences_explain_default_without_writing_a_file(self):
        result = load_preferences(self.path, self.project)
        self.assertFalse(result.error)
        self.assertEqual(result.selection.effect, 'points')
        self.assertIn('기본', result.message)
        self.assertFalse(self.path.exists())

    def test_local_media_round_trips_using_project_relative_path(self):
        save_preferences(self.path, ContentSelection('media', self.media), self.project)
        saved = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(saved, {'version': 1, 'effect': 'media', 'media': 'media/눈.png'})
        result = load_preferences(self.path, self.project)
        self.assertFalse(result.error)
        self.assertEqual(result.selection.media, self.media.resolve())

    def test_external_media_retains_absolute_path(self):
        external = self.folder / 'outside.png'
        external.write_bytes(self.media.read_bytes())
        save_preferences(self.path, ContentSelection('media', external), self.project)
        saved = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(Path(saved['media']), external.resolve())

    def test_missing_saved_media_remains_media_with_error_instead_of_point_fallback(self):
        self.path.write_text(json.dumps({'version': 1, 'effect': 'media', 'media': 'media/missing.mov'}))
        result = load_preferences(self.path, self.project)
        self.assertTrue(result.error)
        self.assertEqual(result.selection.effect, 'media')
        self.assertEqual(result.selection.media, (self.project / 'media/missing.mov').resolve())
        self.assertIn('임시 점으로 바꾸어 실행하지 않습니다', result.message)

    def test_broken_preferences_require_selection_instead_of_silent_default(self):
        for contents in ('not json', '{"version":2,"effect":"points"}', '{"version":1,"effect":"unknown"}'):
            with self.subTest(contents=contents):
                self.path.write_text(contents)
                result = load_preferences(self.path, self.project)
                self.assertTrue(result.error)
                self.assertIsNone(result.selection)

    def test_invalid_new_media_does_not_replace_previous_valid_choice(self):
        save_preferences(self.path, ContentSelection('points'), self.project)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            save_preferences(self.path, ContentSelection('media', self.project / 'missing.mov'), self.project)
        self.assertEqual(self.path.read_bytes(), before)

    def test_gui_loads_saved_content_but_explicit_effect_takes_precedence(self):
        save_preferences(self.path, ContentSelection('media', self.media), self.project)
        initial = initial_content_settings(parse_args([]), self.path, self.project)
        self.assertEqual(initial.selection.effect, 'media')
        with patch('projection_preferences.load_preferences') as load:
            explicit = initial_content_settings(parse_args(['gui', '--effect=points']), self.path, self.project)
        load.assert_not_called()
        self.assertEqual(explicit.selection.effect, 'points')

    def test_non_gui_default_project_and_check_ignore_saved_gui_choice(self):
        save_preferences(self.path, ContentSelection('media', self.media), self.project)
        for mode in ('project', 'check', 'recognize'):
            with self.subTest(mode=mode), patch('projection_preferences.load_preferences') as load:
                initial = initial_content_settings(parse_args([mode]), self.path, self.project)
                self.assertEqual(initial.selection.effect, 'points')
                load.assert_not_called()

    def test_initial_restore_does_not_rewrite_preferences(self):
        save_preferences(self.path, ContentSelection('media', self.media), self.project)
        before = self.path.read_bytes()
        with patch('projection_preferences.save_preferences') as save:
            initial_content_settings(parse_args([]), self.path, self.project)
        save.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def test_media_filename_reaches_published_camera_instructions_only(self):
        args = parse_args(['project', '--effect', 'media', '--media', str(self.media)])
        published = build_recognition_command(args, self.folder / 'stop', publish=True)
        self.assertEqual(published[published.index('--project-content-name') + 1], '눈.png')
        self.assertNotIn('--project-content-name', build_recognition_command(args, self.folder / 'stop'))

    def test_project_stage_explains_selected_video_instead_of_dot_output(self):
        selected = ContentSelection('media', self.project / 'media/eyes.mov')
        guide = projection_stage_guide(selected)
        self.assertIn('영상', guide['title'])
        self.assertIn('eyes.mov', guide['result'])
        self.assertIn('영역 확인용', guide['complete'])
        self.assertIn('눈.png', content_title(ContentSelection('media', self.media)))

    def test_old_preferences_use_primary_media_as_only_default_slot_a(self):
        save_preferences(self.path, ContentSelection('media', self.media), self.project)
        loaded = load_preferences(self.path, self.project)
        self.assertEqual(selection_slots(loaded.selection), {'A': self.media.resolve()})

    def test_multiple_slots_round_trip_without_changing_primary_or_effect(self):
        second = self.media.with_name('second.png')
        second.write_bytes(self.media.read_bytes())
        selected = ContentSelection('media', self.media, {'A': self.media, 'B': second})
        save_preferences(self.path, selected, self.project)
        data = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(data['version'], 1)
        self.assertEqual(data['media'], 'media/눈.png')
        self.assertEqual(data['media_slots'], {'A': 'media/눈.png', 'B': 'media/second.png'})
        loaded = load_preferences(self.path, self.project)
        self.assertFalse(loaded.error)
        self.assertEqual(loaded.selection.effect, 'media')
        self.assertEqual(selection_slots(loaded.selection)['B'], second.resolve())

    def test_mismatched_primary_and_slot_a_is_an_explicit_error(self):
        second = self.media.with_name('second.png')
        second.write_bytes(self.media.read_bytes())
        self.path.write_text(json.dumps({'version': 1, 'effect': 'media', 'media': str(self.media),
                                        'media_slots': {'A': str(second)}}))
        loaded = load_preferences(self.path, self.project)
        self.assertTrue(loaded.error)
        self.assertIn('슬롯 A', loaded.message)

    def test_unknown_slot_cannot_be_hidden_and_silently_dropped(self):
        self.path.write_text(json.dumps({'version': 1, 'effect': 'media', 'media': str(self.media),
                                        'media_slots': {'A': str(self.media), 'I': str(self.media)}}))
        loaded = load_preferences(self.path, self.project)
        self.assertTrue(loaded.error)
        self.assertIsNone(loaded.selection)

    def test_session_snapshot_is_absolute_and_not_changed_by_later_gui_edits(self):
        second = self.media.with_name('second.png')
        second.write_bytes(self.media.read_bytes())
        slots = {'A': self.media, 'B': second}
        snapshot = write_media_library(self.folder / 'session' / 'media_library.json',
                                       ContentSelection('media', self.media, slots))
        before = snapshot.read_bytes()
        slots.pop('B')
        self.assertEqual(snapshot.read_bytes(), before)
        loaded = read_media_library(snapshot)
        self.assertEqual(list(loaded), ['A', 'B'])
        self.assertTrue(all(path.is_absolute() for path in loaded.values()))

    def test_unregistered_slots_are_not_filled_with_the_default_video(self):
        snapshot = write_media_library(self.folder / 'session.json', ContentSelection('media', self.media))
        self.assertEqual(list(read_media_library(snapshot)), ['A'])

    def test_single_object_flag_does_not_override_saved_video_selection(self):
        save_preferences(self.path, ContentSelection('media', self.media), self.project)
        loaded = initial_content_settings(parse_args(['gui', '--single-object']), self.path, self.project)
        self.assertEqual(loaded.selection.media, self.media.resolve())
        self.assertEqual(loaded.selection.effect, 'media')


if __name__ == '__main__':
    unittest.main()
