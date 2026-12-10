"""Storyboard sequencing, pause/voice sync and errors without audio hardware."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scenario_playback import PygameAudio, ScenarioPlayer, temporary_face
from scenario_project import new_project


class Clock:
    def __init__(self):
        self.value = 100.

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class Audio:
    def __init__(self, duration=3.):
        self.events = []
        self.length = duration

    def duration(self, path):
        self.events.append(('duration', Path(path).name))
        return self.length

    def play(self, path):
        self.events.append(('play', Path(path).name))

    def stop(self):
        self.events.append(('stop',))

    def pause(self):
        self.events.append(('pause',))

    def resume(self):
        self.events.append(('resume',))

    def close(self):
        self.events.append(('close',))


def cue(number, role='plant', kind='line', **extra):
    return {'id': f'test_{number:02}', 'role': role, 'kind': kind,
            'title': f'장면 {number}', 'text': '테스트 대사', 'expression': 'worry',
            'video': None, 'audio': None, 'duration_s': 4., **extra}


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.project_path = self.root / 'project.json'
        self.clock, self.audio = Clock(), Audio()
        self.project = new_project()
        self.project['scenarios'] = [{'id': 'test', 'name': '시험', 'cues': [
            cue(1), cue(2, role=None, kind='wait'), cue(3, role='calendar')]}]
        self.player = ScenarioPlayer(self.project, self.project_path, audio=self.audio, clock=self.clock)
        self.addCleanup(self.player.close)

    def asset(self, name, kind, image=None):
        path = self.root / name
        if image is not None:
            cv2.imencode('.png', image)[1].tofile(path)
        else:
            path.write_bytes(b'fake audio; tests use an injected audio backend')
        asset_id = 'asset_' + str(len(self.project['assets']))
        self.project['assets'][asset_id] = {'name': name, 'path': name, 'kind': kind}
        return asset_id

    def video(self, name='테스트.avi', frame_count=4):
        path = self.root / name
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 2., (32, 32))
        self.assertTrue(writer.isOpened())
        try:
            colors = ((0, 0, 240), (0, 230, 0), (220, 0, 0), (180, 180, 180))
            for index in range(frame_count):
                bgr = colors[index % len(colors)]
                writer.write(np.full((32, 32, 3), bgr, np.uint8))
        finally:
            writer.release()
        asset_id = 'asset_' + str(len(self.project['assets']))
        self.project['assets'][asset_id] = {'name': name, 'path': name, 'kind': 'video'}
        return asset_id

    def timer_project(self):
        self.project['scenarios'][0]['cues'] = [
            cue(1, 'clock', 'timer_start', timer_seconds=600),
            cue(2, 'tumbler'), cue(3, None, 'wait'), cue(4, 'clock', 'timer_end')]

    def test_constructor_opens_no_audio_device_and_stop_is_black(self):
        with patch('scenario_playback.PygameAudio._mixer') as mixer:
            player = ScenarioPlayer(new_project(), self.project_path, clock=self.clock)
            self.assertEqual(player.status, 'stopped')
            self.assertTrue(all(not frame.any() for frame in player.frames().values()))
            player.close()
            mixer.assert_not_called()

    def test_temporary_line_returns_idle_without_automatically_advancing(self):
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.active_role, 'plant')
        self.assertIn('임시 표정', self.player.message)
        self.assertIn('음성 미등록', self.player.message)
        self.assertEqual(set(self.player.frames()), {'plant', 'calendar', 'clock', 'tumbler'})
        self.clock.advance(4.1)
        self.assertEqual(self.player.tick(), 'waiting')
        self.assertEqual(self.player.cue_index, 0)
        self.assertIsNone(self.player.active_role)
        self.assertTrue(self.player.frames()['plant'].any())
        self.assertFalse(any(event[0] == 'play' for event in self.audio.events))

    def test_wait_cue_requires_operator_next_and_never_speaks(self):
        self.player.play(1)
        self.clock.advance(3600)
        self.assertEqual(self.player.tick(), 'waiting')
        self.assertEqual(self.player.cue_index, 1)
        self.assertTrue(self.player.next())
        self.assertEqual(self.player.cue_index, 2)
        self.assertEqual(self.player.active_role, 'calendar')

    def test_end_is_black_and_requires_explicit_restart(self):
        self.player.play(2)
        self.assertFalse(self.player.next())
        self.assertEqual(self.player.status, 'finished')
        self.assertTrue(all(not frame.any() for frame in self.player.frames().values()))
        self.player.play(0)
        self.assertEqual(self.player.status, 'playing')

    def test_audio_duration_governs_and_replay_restarts_voice(self):
        audio_id = self.asset('화분.wav', 'audio')
        self.project['scenarios'][0]['cues'][0]['audio'] = audio_id
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.duration, 3.)
        self.clock.advance(2.5)
        self.assertEqual(self.player.tick(), 'playing')
        self.player.play()
        self.assertEqual(self.player.elapsed, 0.)
        self.assertEqual(sum(item[0] == 'play' for item in self.audio.events), 2)
        self.clock.advance(3.01)
        self.player.tick()
        self.assertEqual(self.player.status, 'waiting')
        self.assertEqual(self.audio.events[-1], ('stop',))

    def test_new_cue_stops_previous_voice_before_starting_new_one(self):
        audio_id = self.asset('첫 음성.mp3', 'audio')
        other = self.asset('두번째 음성.ogg', 'audio')
        self.project['scenarios'][0]['cues'][0]['audio'] = audio_id
        self.project['scenarios'][0]['cues'][2]['audio'] = other
        self.player.play(0)
        self.audio.events.clear()
        self.player.play(2)
        play_index = self.audio.events.index(('play', '두번째 음성.ogg'))
        self.assertIn(('stop',), self.audio.events[:play_index])

    def test_video_starts_at_zero_even_if_not_rendered_until_later(self):
        video_id = self.video()
        self.project['scenarios'][0]['cues'][0]['video'] = video_id
        self.player.play()
        self.assertEqual(self.player.duration, 2.)
        self.clock.advance(1.1)
        np.testing.assert_allclose(self.player.frames()['plant'][10, 10], [0, 0, 220], atol=3)
        self.player.play()
        np.testing.assert_allclose(self.player.frames()['plant'][10, 10], [240, 0, 0], atol=3)

    def test_short_video_loops_until_longer_voice_finishes(self):
        video_id, audio_id = self.video(), self.asset('긴 음성.wav', 'audio')
        self.audio.length = 5.
        self.project['scenarios'][0]['cues'][0].update(video=video_id, audio=audio_id)
        self.player.play()
        self.clock.advance(2.1)
        self.assertEqual(self.player.tick(), 'playing')
        np.testing.assert_allclose(self.player.frames()['plant'][10, 10], [240, 0, 0], atol=3)

    def test_longest_keeps_seven_second_video_after_five_second_voice(self):
        video_id = self.video(frame_count=14)
        audio_id = self.asset('짧은 음성.wav', 'audio')
        self.audio.length = 5.
        self.player.cues[0].update(video=video_id, audio=audio_id, playback_end='longest')
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.duration, 7.)
        self.clock.advance(5.1)
        self.assertEqual(self.player.tick(), 'playing')
        self.assertEqual(self.player.active_role, 'plant')
        np.testing.assert_allclose(self.player.frames()['plant'][10, 10], [0, 0, 220], atol=3)
        self.clock.advance(1.8)
        self.assertEqual(self.player.tick(), 'playing')
        self.clock.advance(.11)
        self.assertEqual(self.player.tick(), 'waiting')
        self.assertIsNone(self.player.active_role)
        self.assertEqual(sum(event[0] == 'play' for event in self.audio.events), 1)

    def test_default_narration_policy_still_ends_before_longer_video(self):
        self.audio.length = 5.
        self.player.cues[0].update(video=self.video(frame_count=14),
                                   audio=self.asset('음성.wav', 'audio'))
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.duration, 5.)
        self.clock.advance(5.01)
        self.assertEqual(self.player.tick(), 'waiting')

    def test_longest_short_video_loops_without_restarting_longer_voice(self):
        self.audio.length = 5.
        self.player.cues[0].update(video=self.video(),
                                   audio=self.asset('긴 음성.wav', 'audio'),
                                   playback_end='longest')
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.duration, 5.)
        for elapsed in (2.1, 4.1):
            self.clock.value = 100. + elapsed
            self.assertEqual(self.player.tick(), 'playing')
            np.testing.assert_allclose(self.player.frames()['plant'][10, 10], [240, 0, 0], atol=3)
        self.assertEqual(sum(event[0] == 'play' for event in self.audio.events), 1)
        self.clock.advance(.91)
        self.assertEqual(self.player.tick(), 'waiting')

    def test_longest_pause_and_replay_preserve_complete_video_time(self):
        self.audio.length = 5.
        self.player.cues[0].update(video=self.video(frame_count=14),
                                   audio=self.asset('음성.wav', 'audio'),
                                   playback_end='longest')
        self.assertTrue(self.player.play())
        self.clock.advance(5.5)
        before = self.player.frames()['plant']
        self.assertTrue(self.player.pause())
        self.clock.advance(100.)
        np.testing.assert_array_equal(self.player.frames()['plant'], before)
        self.assertEqual(self.player.elapsed, 5.5)
        self.assertTrue(self.player.resume())
        self.clock.advance(.6)
        self.assertEqual(self.player.tick(), 'playing')
        self.assertAlmostEqual(self.player.elapsed, 6.1)
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.elapsed, 0.)
        np.testing.assert_allclose(self.player.frames()['plant'][10, 10], [240, 0, 0], atol=3)
        self.clock.advance(6.9)
        self.assertEqual(self.player.tick(), 'playing')
        self.clock.advance(.11)
        self.assertEqual(self.player.tick(), 'waiting')
        self.assertEqual(sum(event[0] == 'play' for event in self.audio.events), 2)

    def test_longest_without_voice_preserves_video_duration(self):
        self.player.cues[0].update(video=self.video(frame_count=14), playback_end='longest')
        self.assertTrue(self.player.play())
        self.assertEqual(self.player.duration, 7.)
        self.clock.advance(7.01)
        self.assertEqual(self.player.tick(), 'waiting')
        self.assertFalse(any(event[0] == 'play' for event in self.audio.events))

    def test_unknown_playback_end_fails_before_starting_voice(self):
        self.player.cues[0].update(audio=self.asset('음성.wav', 'audio'), playback_end='shortest')
        self.assertFalse(self.player.play())
        self.assertEqual(self.player.status, 'error')
        self.assertIn('재생 종료 방식', self.player.error)
        self.assertFalse(any(event[0] == 'play' for event in self.audio.events))
        self.assertTrue(all(not frame.any() for frame in self.player.frames().values()))

    def test_pause_freezes_video_audio_and_timer_until_resume(self):
        self.timer_project()
        audio_id, video_id = self.asset('시계.wav', 'audio'), self.video()
        self.audio.length = 30.
        self.player.cues[0].update(audio=audio_id, video=video_id)
        self.player.play()
        self.clock.advance(1.)
        before = self.player.frames()['clock']
        self.assertTrue(self.player.pause())
        self.clock.advance(100.)
        during = self.player.frames()['clock']
        np.testing.assert_array_equal(before, during)
        self.assertEqual(self.player.elapsed, 1.)
        self.assertEqual(self.player.timer_remaining, 599.)
        self.assertIn(('pause',), self.audio.events)
        self.assertTrue(self.player.resume())
        self.clock.advance(2.)
        self.player.tick()
        self.assertEqual(self.player.elapsed, 3.)
        self.assertEqual(self.player.timer_remaining, 597.)
        self.assertIn(('resume',), self.audio.events)

    def test_timer_continues_across_cues_but_never_auto_speaks(self):
        self.timer_project()
        self.player.play(0)
        self.clock.advance(20.)
        self.player.play(1)
        self.assertEqual(self.player.timer_remaining, 580.)
        self.clock.advance(580.)
        self.player.tick()
        self.assertEqual(self.player.timer_remaining, 0.)
        self.assertEqual(self.player.cue_index, 1)
        self.assertEqual(self.player.status, 'waiting')
        self.assertIn('타이머가 끝', self.player.message)
        self.assertTrue(self.player.play(3))

    def test_timer_end_requires_timer_or_explicit_rehearsal_shortcut(self):
        self.timer_project()
        self.assertFalse(self.player.play(3))
        self.assertEqual(self.player.status, 'waiting')
        self.player.play(0)
        self.assertFalse(self.player.play(3))
        self.assertTrue(self.player.finish_timer())
        self.assertEqual(self.player.current_cue['kind'], 'timer_end')
        self.assertEqual(self.player.status, 'playing')
        self.assertIn('리허설', self.player.message)
        self.player.play(0)
        self.assertEqual(self.player.timer_remaining, 600.)

    def test_stop_resets_timer_and_stops_voice_and_frames(self):
        self.timer_project()
        self.player.play()
        self.clock.advance(10.)
        self.player.pause()
        self.player.stop()
        self.assertEqual(self.player.status, 'stopped')
        self.assertEqual(self.player.timer_remaining, 0.)
        self.assertFalse(self.player.timer_running)
        self.assertTrue(all(not frame.any() for frame in self.player.frames().values()))

    def test_selected_missing_asset_fails_closed_instead_of_temporary_success(self):
        self.player.cues[0]['video'] = 'missing'
        self.assertFalse(self.player.play())
        self.assertEqual(self.player.status, 'error')
        self.assertTrue(self.player.error)
        self.assertTrue(all(not frame.any() for frame in self.player.frames().values()))

    def test_audio_device_error_stops_and_does_not_leave_video_running(self):
        self.player.cues[0]['audio'] = self.asset('화분.wav', 'audio')
        with patch.object(self.audio, 'play', side_effect=RuntimeError('장치 없음')):
            self.assertFalse(self.player.play())
        self.assertEqual(self.player.status, 'error')
        self.assertIn('장치 없음', self.player.error)
        self.assertIsNone(self.player.active_role)

    def test_broken_idle_asset_is_explicit_error_not_fallback(self):
        self.project['idle']['calendar']['video'] = self.asset('깨진.png', 'image')
        self.player.play()
        self.assertTrue(all(not frame.any() for frame in self.player.frames().values()))
        self.assertEqual(self.player.status, 'error')

    def test_custom_idle_image_keeps_alpha_and_source_rgb(self):
        asset_id = self.asset('대기.png', 'image', np.full((20, 30, 4), [30, 70, 210, 123], np.uint8))
        self.project['idle']['calendar']['video'] = asset_id
        self.player.play()
        np.testing.assert_array_equal(self.player.frames()['calendar'][0, 0], [210, 70, 30, 123])

    def test_selecting_scenario_stops_and_resets_timer(self):
        self.timer_project()
        other = deepcopy(self.project['scenarios'][0])
        other['id'] = 'second'
        self.project['scenarios'].append(other)
        self.player.play()
        self.player.select_scenario('second')
        self.assertEqual(self.player.status, 'stopped')
        self.assertEqual(self.player.timer_remaining, 0.)
        self.assertEqual(self.player.cue_index, 0)

    def test_real_wav_length_does_not_open_audio_device(self):
        path = self.root / '길이.wav'
        with wave.open(str(path), 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(bytes(16000))
        sound = PygameAudio()
        with patch.object(sound, '_mixer') as mixer:
            self.assertEqual(sound.duration(path), 1.)
            self.assertEqual(sound.duration(path), 1.)
            mixer.assert_not_called()
        sound.close()

    def test_generated_test_expression_is_visible_rgb_on_black(self):
        frame = temporary_face('worry', 1.)
        self.assertEqual(frame.shape, (320, 320, 3))
        self.assertEqual(frame.dtype, np.uint8)
        self.assertTrue(frame.any())
        self.assertFalse(frame[0].any())


if __name__ == '__main__':
    unittest.main()
