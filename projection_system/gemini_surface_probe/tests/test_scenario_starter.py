"""First-run shared starter copy, without user projects, hardware or desktop UI."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scenario_starter as starter
import scenario_console as console
from scenario_project import new_project, save_project, load_project, resolve_asset, ScenarioProjectError
from scenario_setup import default_setup


class StarterProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'starter' / 'project.json'
        self.destination = self.root / 'default' / 'project.json'
        self.project = new_project()
        self.project['projection_setup'] = default_setup()
        self.project['assets'] = {
            'video': {'name': 'Prepared projection', 'path': 'assets/intro/plant.mp4', 'kind': 'video'},
            'voice': {'name': 'Prepared voice', 'path': 'assets/intro/plant.mp3', 'kind': 'audio'},
        }
        cue = self.project['scenarios'][0]['cues'][1]
        cue.update(video='video', audio='voice', playback_end='longest')
        for asset_id, data in (('video', b'projection video'), ('voice', b'voice recording')):
            path = self.source.parent / self.project['assets'][asset_id]['path']
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.source.parent / 'notes.txt').write_text('shared companion file', encoding='utf-8')
        save_project(self.project, self.source)

    def snapshot(self, folder):
        return {path.relative_to(folder).as_posix(): path.read_bytes()
                for path in folder.rglob('*') if path.is_file()}

    def test_first_run_copies_complete_starter_and_preserves_relative_media_links(self):
        original = self.snapshot(self.source.parent)
        self.assertTrue(starter.ensure_starter_project(self.destination, self.source))
        copied = load_project(self.destination)
        self.assertEqual(copied, self.project)
        self.assertEqual(self.snapshot(self.source.parent), original)
        for asset_id in self.project['assets']:
            self.assertEqual(resolve_asset(copied, self.destination, asset_id).read_bytes(),
                             resolve_asset(self.project, self.source, asset_id).read_bytes())
        self.assertEqual((self.destination.parent / 'notes.txt').read_text(), 'shared companion file')
        self.assertEqual(list(self.destination.parent.glob('.starter-copy-*')), [])
        # Copied content must be independent of its source, including on NTFS.
        resolve_asset(copied, self.destination, 'video').write_bytes(b'local replacement')
        self.assertEqual(self.snapshot(self.source.parent), original)

    def test_existing_project_is_never_read_or_overwritten_by_bootstrap(self):
        self.destination.parent.mkdir()
        existing = b'Existing local project: even malformed content is preserved.'
        self.destination.write_bytes(existing)
        before = self.snapshot(self.destination.parent)
        self.assertFalse(starter.ensure_starter_project(self.destination, self.root / 'missing-starter.json'))
        self.assertEqual(self.snapshot(self.destination.parent), before)

    def test_updated_shared_starter_does_not_replace_existing_local_work(self):
        starter.ensure_starter_project(self.destination, self.source)
        local = load_project(self.destination)
        local['projection_setup'].update(display_index=3, device_index=2)
        local['scenarios'][0]['cues'][1]['text'] = 'Local rehearsal edit'
        save_project(local, self.destination)
        before = self.snapshot(self.destination.parent)
        self.project['scenarios'][0]['cues'][1]['text'] = 'Updated shared version'
        save_project(self.project, self.source)
        (self.source.parent / 'assets/intro/plant.mp4').write_bytes(b'new shared video')
        self.assertFalse(starter.ensure_starter_project(self.destination, self.source))
        self.assertEqual(self.snapshot(self.destination.parent), before)

    def test_metadata_is_published_only_after_all_files_are_available(self):
        original_publish = starter._publish_new
        seen_metadata = []
        def publish(source, target):
            if target == self.destination:
                seen_metadata.append(True)
                self.assertFalse(target.exists())
                for asset_id in self.project['assets']:
                    self.assertTrue(resolve_asset(self.project, self.destination, asset_id).is_file())
                self.assertTrue((self.destination.parent / 'notes.txt').is_file())
            else:
                self.assertFalse(self.destination.exists())
            return original_publish(source, target)
        with patch.object(starter, '_publish_new', side_effect=publish):
            self.assertTrue(starter.ensure_starter_project(self.destination, self.source))
        self.assertEqual(seen_metadata, [True])

    def test_interrupted_publication_resumes_without_partial_files_or_metadata(self):
        original_publish = starter._publish_new
        calls = 0
        def interrupt(source, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('simulated storage interruption')
            return original_publish(source, target)
        with patch.object(starter, '_publish_new', side_effect=interrupt):
            with self.assertRaises(ScenarioProjectError):
                starter.ensure_starter_project(self.destination, self.source)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.destination.parent.glob('.starter-copy-*')), [])
        complete_partial = self.snapshot(self.destination.parent)
        self.assertEqual(len(complete_partial), 1)
        self.assertTrue(starter.ensure_starter_project(self.destination, self.source))
        for relative, data in complete_partial.items():
            self.assertEqual((self.destination.parent / relative).read_bytes(), data)
        self.assertEqual(load_project(self.destination), self.project)

    def test_copy_failure_leaves_no_published_data_and_can_be_retried(self):
        with patch.object(starter.shutil, 'copy2', side_effect=OSError('disk unavailable')):
            with self.assertRaises(ScenarioProjectError):
                starter.ensure_starter_project(self.destination, self.source)
        self.assertEqual(self.snapshot(self.destination.parent), {})
        self.assertTrue(starter.ensure_starter_project(self.destination, self.source))

    def test_partial_local_file_with_different_content_is_preserved(self):
        conflict = self.destination.parent / 'assets/intro/plant.mp4'
        conflict.parent.mkdir(parents=True)
        conflict.write_bytes(b'local original')
        with self.assertRaisesRegex(ScenarioProjectError, '덮어쓰지'):
            starter.ensure_starter_project(self.destination, self.source)
        self.assertEqual(conflict.read_bytes(), b'local original')
        self.assertFalse(self.destination.exists())

    def test_concurrent_project_creation_cannot_be_overwritten(self):
        original_publish = starter._publish_new
        other = new_project(); other['name'] = 'Created elsewhere'
        def publish(source, target):
            if target == self.destination:
                save_project(other, target)
            return original_publish(source, target)
        with patch.object(starter, '_publish_new', side_effect=publish):
            self.assertFalse(starter.ensure_starter_project(self.destination, self.source))
        self.assertEqual(load_project(self.destination), other)

    def test_missing_media_and_escaping_asset_paths_fail_before_copy(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                project = deepcopy(self.project)
                project['assets']['video']['path'] = 'assets/missing.mp4' if missing else '../outside.mp4'
                self.source.write_text(json.dumps(project), encoding='utf-8')
                with self.assertRaises(ScenarioProjectError):
                    starter.ensure_starter_project(self.destination, self.source)
                self.assertFalse(self.destination.parent.exists())

    def test_destination_cannot_be_nested_in_shared_starter(self):
        with self.assertRaises(ScenarioProjectError):
            starter.ensure_starter_project(self.source.parent / 'nested/project.json', self.source)
        self.assertFalse((self.source.parent / 'nested').exists())

    def test_extra_starter_symlink_cannot_copy_files_from_outside_package(self):
        external = self.root / 'external.txt'; external.write_text('outside')
        try:
            (self.source.parent / 'linked.txt').symlink_to(external)
        except OSError:
            self.skipTest('This system does not permit test symlinks')
        with self.assertRaises(ScenarioProjectError):
            starter.ensure_starter_project(self.destination, self.source)
        self.assertFalse(self.destination.parent.exists())
        self.assertEqual(external.read_text(), 'outside')

    def test_existing_destination_directory_link_cannot_escape_local_project(self):
        external = self.root / 'external'; external.mkdir()
        self.destination.parent.mkdir()
        try:
            (self.destination.parent / 'assets').symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest('This system does not permit test symlinks')
        with self.assertRaises(ScenarioProjectError):
            starter.ensure_starter_project(self.destination, self.source)
        self.assertEqual(list(external.iterdir()), [])
        self.assertFalse(self.destination.exists())

    def test_default_console_uses_starter_but_custom_new_project_remains_empty(self):
        def bootstrap(path):
            return starter.ensure_starter_project(path, self.source)
        with patch.object(console, 'DEFAULT_PROJECT', self.destination), \
                patch.object(console, 'ensure_starter_project', side_effect=bootstrap) as initialize:
            self.assertEqual(console.load_initial_project(self.destination), self.project)
            initialize.assert_called_once_with(self.destination.resolve())
            initialize.reset_mock()
            custom = self.root / 'custom/project.json'
            self.assertEqual(console.load_initial_project(custom), new_project())
            initialize.assert_not_called()

    def test_copied_project_remains_portable_after_directory_copy(self):
        starter.ensure_starter_project(self.destination, self.source)
        relocated = self.root / 'another machine' / 'project.json'
        shutil.copytree(self.destination.parent, relocated.parent)
        project = load_project(relocated)
        for asset_id in project['assets']:
            self.assertTrue(resolve_asset(project, relocated, asset_id).is_file())
            self.assertFalse(Path(project['assets'][asset_id]['path']).is_absolute())

    def test_bundled_starter_has_five_portable_files_and_neutral_device_setup(self):
        bundled = load_project(starter.DEFAULT_STARTER)
        self.assertEqual(len(bundled['assets']), 5)
        self.assertEqual(sorted(asset['kind'] for asset in bundled['assets'].values()),
                         ['audio', 'audio', 'video', 'video', 'video'])
        self.assertIsNone(bundled['projection_setup']['display_index'])
        self.assertEqual(bundled['projection_setup']['role_profiles'], {})
        expected = {key: hashlib.sha256(resolve_asset(bundled, starter.DEFAULT_STARTER, key).read_bytes()).hexdigest()
                    for key in bundled['assets']}
        self.assertTrue(starter.ensure_starter_project(self.destination))
        copied = load_project(self.destination)
        self.assertEqual(copied['scenarios'], bundled['scenarios'])
        for key, digest in expected.items():
            self.assertEqual(hashlib.sha256(resolve_asset(copied, self.destination, key).read_bytes()).hexdigest(), digest)


if __name__ == '__main__':
    unittest.main()
