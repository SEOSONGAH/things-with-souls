"""Operator-facing selection rules without opening hardware or a Tk desktop."""
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scenario_console import ScenarioConsole, asset_choices, required_roles, import_summary
from scenario_project import new_project


class ConsoleRulesTests(unittest.TestCase):
    def test_duplicate_basenames_remain_individually_selectable(self):
        project = new_project()
        project['assets'] = {
            'one': {'name': '눈.mp4', 'path': 'assets/first/눈.mp4', 'kind': 'video'},
            'two': {'name': '눈.mp4', 'path': 'assets/second/눈.mp4', 'kind': 'video'},
            'voice': {'name': '인사.wav', 'path': 'assets/인사.wav', 'kind': 'audio'},
        }
        choices = asset_choices(project, {'video', 'image'})
        self.assertEqual(set(choices.values()), {None, 'one', 'two'})
        self.assertEqual(len(choices), 3)
        self.assertIn('first/눈.mp4', next(label for label, value in choices.items() if value == 'one'))
        self.assertIn('second/눈.mp4', next(label for label, value in choices.items() if value == 'two'))

    def test_scenario_role_gate_ignores_user_waits(self):
        project = new_project()
        self.assertEqual([required_roles(s) for s in project['scenarios']], [
            ['calendar', 'plant'], ['calendar', 'clock', 'tumbler'], ['calendar', 'tumbler']])

    def test_import_report_distinguishes_unassigned_and_ambiguous(self):
        summary = import_summary({'imported': [{'name': 'x'}], 'matched': [],
                                  'unmatched': ['x'], 'ambiguous': [{'cue_id': 'intro_02', 'field': 'video'}],
                                  'skipped': [{'name': 'script.exe', 'reason': '지원하지 않는 형식'}]})
        self.assertIn('미연결 1개', summary)
        self.assertIn('중복 후보 1개', summary)
        self.assertIn('intro_02 / video', summary)
        self.assertIn('script.exe', summary)
        self.assertNotIn('재생 성공', summary)

    def test_next_from_stopped_plays_selected_cue_instead_of_skipping_it(self):
        console = ScenarioConsole.__new__(ScenarioConsole)
        console.player = Mock(status='stopped')
        console.selected_index = 0
        console._check_play = Mock(return_value=True)
        console._select_playing_cue = Mock()
        console._next()
        console.player.play.assert_called_once_with(0)
        console.player.next.assert_not_called()

    def test_play_does_not_start_when_busy(self):
        console = ScenarioConsole.__new__(ScenarioConsole)
        console.player = Mock()
        console.selected_index = 1
        console._check_play = Mock(return_value=False)
        console._play()
        console.player.play.assert_not_called()

    def test_error_blacks_output_and_stops_voice_before_modal(self):
        console = ScenarioConsole.__new__(ScenarioConsole)
        order = []
        console._stop = lambda: order.append('stop')
        console.status = Mock()
        console.messagebox = Mock()
        console.messagebox.showerror.side_effect = lambda *a, **k: order.append('dialog')
        console.root = object()
        console._error('파일 오류')
        self.assertEqual(order, ['stop', 'dialog'])


if __name__ == '__main__':
    unittest.main()
