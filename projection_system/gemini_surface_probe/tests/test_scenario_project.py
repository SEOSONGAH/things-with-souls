"""ZIP package import and storyboard persistence; no device/audio dependencies."""
from copy import deepcopy
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scenario_project as sp


class ScenarioProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / '프로젝트' / 'project.json'

    def tearDown(self):
        self.temp.cleanup()

    def archive(self, members, name='영상 묶음.zip'):
        archive = self.root / name
        with zipfile.ZipFile(archive, 'w') as handle:
            for filename, data in members:
                handle.writestr(filename, data)
        return archive

    def test_storyboards_roles_and_waits_are_independent(self):
        a, b = sp.new_project(), sp.new_project()
        sp.validate_project(a)
        self.assertEqual(set(a['idle']), {'plant', 'calendar', 'clock', 'tumbler'})
        self.assertEqual([len(x['cues']) for x in a['scenarios']], [5, 6, 5])
        self.assertEqual(a['scenarios'][1]['cues'][2]['kind'], 'timer_start')
        self.assertEqual(a['scenarios'][1]['cues'][2]['timer_seconds'], 600)
        self.assertEqual(a['scenarios'][1]['cues'][-1]['kind'], 'timer_end')
        self.assertEqual(a['scenarios'][0]['cues'][0]['kind'], 'wait')
        a['scenarios'][0]['cues'][1]['text'] = 'edited'
        self.assertNotEqual(a['scenarios'][0]['cues'][1]['text'], b['scenarios'][0]['cues'][1]['text'])

    def test_batch_korean_assets_auto_match_and_project_roundtrip(self):
        archive = self.archive([
            ('초기_02_화분.mp4', b'video bytes'),
            ('intro_02_plant.wav', b'audio bytes'),
            ('유능/03_알람시계.wav', b'timer audio'),
            ('걱정 공통.png', b'image bytes'),
            ('manifest.json', b'{"run":"never execute"}'),
            ('install.exe', b'not run'),
        ])
        before_zip = archive.read_bytes()
        original = sp.new_project()
        project, report = sp.import_zip(archive, original, self.path)
        self.assertEqual(original['assets'], {})
        self.assertEqual(len(report['imported']), 4)
        self.assertEqual(len(report['matched']), 3)
        self.assertEqual(len(report['unmatched']), 1)
        self.assertEqual(len(report['skipped']), 2)
        first = project['scenarios'][0]['cues'][1]
        self.assertIsNotNone(first['video'])
        self.assertIsNotNone(first['audio'])
        self.assertEqual(sp.resolve_asset(project, self.path, first['video']).read_bytes(), b'video bytes')
        self.assertFalse(self.path.exists(), 'Importer must not save over a project implicitly')
        sp.save_project(project, self.path)
        self.assertEqual(sp.load_project(self.path), project)
        self.assertEqual(archive.read_bytes(), before_zip)
        self.assertFalse(any(p.name.endswith('.exe') for p in self.path.parent.rglob('*')))

    def test_longest_playback_policy_survives_save_and_rejects_invalid_value(self):
        project = sp.new_project()
        cue = project['scenarios'][0]['cues'][1]
        cue['playback_end'] = 'longest'
        sp.save_project(project, self.path)
        self.assertEqual(sp.load_project(self.path)['scenarios'][0]['cues'][1]['playback_end'], 'longest')
        saved = self.path.read_bytes()
        cue['playback_end'] = 'forever'
        with self.assertRaises(sp.ScenarioProjectError):
            sp.save_project(project, self.path)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_ambiguous_videos_stay_unassigned_and_existing_assignment_is_preserved(self):
        archive = self.archive([('intro_02_a.mp4', b'a'), ('intro_02_b.png', b'b'),
                                ('intro_02_a.wav', b'audio')])
        project, report = sp.import_zip(archive, sp.new_project(), self.path)
        cue = project['scenarios'][0]['cues'][1]
        self.assertIsNone(cue['video'])
        self.assertIsNotNone(cue['audio'])
        self.assertEqual(len(report['ambiguous']), 1)
        audio_before = cue['audio']
        paths_before = {key: asset['path'] for key, asset in project['assets'].items()}
        archive = self.archive([('intro_02_replacement.wav', b'new')], name='new.zip')
        second, second_report = sp.import_zip(archive, project, self.path)
        self.assertEqual(second['scenarios'][0]['cues'][1]['audio'], audio_before)
        self.assertEqual(len(second_report['preserved']), 1)
        self.assertEqual({key: second['assets'][key]['path'] for key in paths_before}, paths_before)
        self.assertEqual(sp.resolve_asset(second, self.path, audio_before).read_bytes(), b'audio')

    def test_only_explicit_scene_names_are_matched(self):
        examples = {
            'intro_02_video.mp4': 'intro_02', '초기-2-화분.mov': 'intro_02',
            '감정_02_텀블러.wav': 'emotion_02', 'emotion/05_수용.mp4': 'emotion_05',
            '유능/03 알림.wav': 'competence_03', '사용초기_04.mp4': 'intro_04',
            'eyes.mp4': None, '화분_걱정.mp4': None, 'foo_intro_02.mp4': None,
            'intro_02again.mp4': None,
        }
        for filename, expected in examples.items():
            with self.subTest(filename=filename):
                self.assertEqual(sp.cue_id_from_filename(filename), expected)

    def test_wait_scene_media_is_imported_but_not_connected_as_playable(self):
        archive = self.archive([('intro_01_물주기.mp4', b'video'),
                                ('유능_02_사용자.wav', b'voice')])
        project, report = sp.import_zip(archive, sp.new_project(), self.path)
        self.assertEqual(len(report['imported']), 2)
        self.assertEqual(len(report['unmatched']), 2)
        self.assertEqual(len(report['warnings']), 2)
        self.assertFalse(report['matched'])
        self.assertIsNone(project['scenarios'][0]['cues'][0]['video'])
        self.assertIsNone(project['scenarios'][1]['cues'][1]['audio'])

    def test_legacy_cp949_zip_name_can_be_recovered(self):
        intended = '초기_02_화분.mp4'
        info = zipfile.ZipInfo(intended.encode('cp949').decode('cp437'))
        info.flag_bits = 0
        self.assertEqual(sp._zip_name(info), intended)
        western = zipfile.ZipInfo('café.mp4')
        self.assertEqual(sp._zip_name(western), 'café.mp4')

    def test_traversal_absolute_ads_and_windows_reserved_paths_rejected_before_extraction(self):
        for unsafe in ('../escape.mp4', 'a/../../escape.mp4', '/escape.mp4',
                       r'C:\escape.mp4', r'\\server\share\x.mp4',
                       'ok.mp4:stream', 'CON.mp4', 'a/NUL.wav', 'folder./clip.mp4',
                       'a/../x.exe', 'a//clip.mp4'):
            with self.subTest(path=unsafe):
                archive = self.archive([(unsafe, b'x')])
                with self.assertRaises(sp.ScenarioProjectError):
                    sp.import_zip(archive, sp.new_project(), self.path)
                self.assertFalse(self.path.parent.exists())

    def test_symlink_case_collision_and_file_directory_collision_are_rejected(self):
        link = zipfile.ZipInfo('link.mp4')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        invalid_members = [
            [(link, b'../../outside')],
            [('INTRO_02.mp4', b'x'), ('intro_02.mp4', b'y')],
            [('a', b'file'), ('a/clip.mp4', b'video')],
            [('같은.png', b'a'), ('같은.png', b'b')],
        ]
        for members in invalid_members:
            with self.subTest(members=str(members)):
                archive = self.archive(members)
                with self.assertRaises(sp.ScenarioProjectError):
                    sp.import_zip(archive, sp.new_project(), self.path)
                self.assertFalse(self.path.parent.exists())

    def test_archive_entry_and_size_limits_apply_even_to_unsupported_files(self):
        archive = self.archive([('first.mp4', b'123456'), ('second.exe', b'123456')])
        with patch.object(sp, 'MAX_TOTAL_BYTES', 10), self.assertRaises(sp.ScenarioProjectError):
            sp.import_zip(archive, sp.new_project(), self.path)
        with patch.object(sp, 'MAX_ENTRIES', 1), self.assertRaises(sp.ScenarioProjectError):
            sp.import_zip(archive, sp.new_project(), self.path)
        self.assertFalse(self.path.parent.exists())

    def test_excessive_compression_ratio_rejected(self):
        archive = self.root / 'compressed.zip'
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as handle:
            handle.writestr('huge.mp4', b'0' * (2 * 1024 ** 2))
        with self.assertRaises(sp.ScenarioProjectError):
            sp.import_zip(archive, sp.new_project(), self.path)

    def test_corrupt_crc_rolls_back_only_new_import(self):
        existing = self.path.parent / 'assets' / 'keep.txt'
        existing.parent.mkdir(parents=True)
        existing.write_text('preserve')
        archive = self.archive([('intro_02.mp4', b'media-content-123')])
        raw = bytearray(archive.read_bytes())
        position = raw.index(b'media-content-123')
        raw[position] ^= 0x01
        archive.write_bytes(raw)
        with self.assertRaises(sp.ScenarioProjectError):
            sp.import_zip(archive, sp.new_project(), self.path)
        self.assertEqual(existing.read_text(), 'preserve')
        self.assertEqual(list(existing.parent.iterdir()), [existing])

    def test_empty_or_unsupported_archive_is_reported_without_creating_media_folder(self):
        archive = self.archive([('readme.txt', b'notes'), ('empty.mp4', b''),
                                ('unsupported.m4a', b'audio'), ('unsupported.aac', b'audio')])
        project, report = sp.import_zip(archive, sp.new_project(), self.path)
        self.assertEqual(project['assets'], {})
        self.assertEqual(len(report['skipped']), 4)
        self.assertFalse(self.path.parent.exists())

    def test_schema_invalid_references_and_nonfinite_times_are_rejected(self):
        mutations = [
            lambda p: p.update(version=True),
            lambda p: p['scenarios'][0]['cues'][0].update(duration_s=float('nan')),
            lambda p: p['scenarios'][0]['cues'][0].update(audio='missing'),
            lambda p: p['scenarios'][0]['cues'][0].update(role='unknown'),
            lambda p: p['scenarios'][1]['cues'][0].update(id='intro_01'),
            lambda p: p['scenarios'][0].update(id=[]),
            lambda p: p['assets'].update(a={'name': 'bad', 'path': 'x.mp4', 'kind': []}),
            lambda p: p['idle'].pop('plant'),
        ]
        for change in mutations:
            project = sp.new_project()
            change(project)
            with self.subTest(change=change), self.assertRaises(sp.ScenarioProjectError):
                sp.validate_project(project)

    def test_asset_resolution_stays_inside_project_and_missing_media_has_clear_error(self):
        project = sp.new_project()
        project['assets']['a'] = {'name': 'test', 'path': '../outside.wav', 'kind': 'audio'}
        with self.assertRaises(sp.ScenarioProjectError):
            sp.resolve_asset(project, self.path, 'a')
        with self.assertRaises(sp.ScenarioProjectError):
            sp.validate_project(project)
        project['assets']['a']['path'] = 'assets/missing.wav'
        sp.validate_project(project)
        with self.assertRaisesRegex(sp.ScenarioProjectError, '미디어 파일이 없습니다'):
            sp.resolve_asset(project, self.path, 'a')

    def test_duplicate_json_keys_and_nonlocal_paths_are_rejected(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"schema":"a", "schema":"b"}', encoding='utf-8')
        with self.assertRaises(sp.ScenarioProjectError):
            sp.load_project(self.path)
        with patch.object(sp.Path, 'resolve') as resolve:
            for path in ('https://host/p.json', r'\\server\share\p.json', 'C:relative.json'):
                with self.subTest(path=path), self.assertRaises(sp.ScenarioProjectError):
                    sp.load_project(path)
            resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
