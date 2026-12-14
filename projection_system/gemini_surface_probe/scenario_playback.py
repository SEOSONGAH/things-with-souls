"""Manual storyboard playback with one narrator and a shared, pausable clock.

This module does not open cameras or projector windows. ``frames()`` supplies
RGB images to the existing masked renderer; it never decides physical geometry.
Missing assignments use visibly documented temporary content. Broken assigned
files stop playback instead of silently pretending that the intended cue played.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import time
import wave

import cv2
import numpy as np

from projection_content import ProjectionContent


ROLE_IDS = ('plant', 'calendar', 'clock', 'tumbler')
FRAME_SIZE = 320


class PlaybackError(ValueError):
    """An assigned source or playback device cannot perform the requested cue."""


class PygameAudio:
    """A lazy, single-voice local audio player for WAV, MP3 and OGG files.

    SDL's music channel streams one narration at a time. No mixer or audio
    device is opened until an audio asset is inspected or played. Compressed
    duration measurement decodes once with Sound; measured lengths are cached.
    """
    def __init__(self, volume=.8):
        self.volume = float(volume)
        if not math.isfinite(self.volume) or not 0 <= self.volume <= 1:
            raise ValueError('음량은 0~1 범위여야 합니다.')
        self._pygame = None
        self._owns_mixer = False
        self._has_audio = False
        self._durations = {}

    def _mixer(self):
        try:
            if self._pygame is None:
                os.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')
                import pygame
                self._pygame = pygame
            if not self._pygame.mixer.get_init():
                self._pygame.mixer.init()
                self._owns_mixer = True
            return self._pygame.mixer
        except Exception as exc:
            raise PlaybackError('음성 출력 장치를 열 수 없습니다. Windows 기본 출력 장치를 확인하세요. ' + str(exc)) from exc

    @staticmethod
    def _path(path):
        source = Path(path)
        if not source.is_file() or source.suffix.casefold() not in ('.wav', '.mp3', '.ogg'):
            raise PlaybackError('읽을 수 있는 WAV, MP3 또는 OGG 음성 파일을 지정하세요.')
        return source

    def duration(self, path):
        source = self._path(path)
        stat = source.stat()
        key = (str(source.resolve()), stat.st_mtime_ns, stat.st_size)
        if key in self._durations:
            return self._durations[key]
        length = None
        if source.suffix.casefold() == '.wav':
            try:
                with wave.open(str(source), 'rb') as audio:
                    length = audio.getnframes() / audio.getframerate()
            except (wave.Error, EOFError, OSError, ZeroDivisionError):
                pass  # SDL also supports WAV encodings absent from wave.py.
        try:
            if length is None:
                sound = self._mixer().Sound(str(source))
                length = sound.get_length()
                del sound
        except Exception as exc:
            raise PlaybackError(f'음성 파일을 해석할 수 없습니다: {source.name}. {exc}') from exc
        if not math.isfinite(length) or length <= 0:
            raise PlaybackError('음성 재생 시간이 올바르지 않습니다: ' + source.name)
        self._durations[key] = float(length)
        return float(length)

    def play(self, path):
        source = self._path(path)
        mixer = self._mixer()
        try:
            mixer.music.stop()
            self._has_audio = False
            mixer.music.load(str(source))
            mixer.music.set_volume(self.volume)
            mixer.music.play(loops=0)
            self._has_audio = True
        except Exception as exc:
            raise PlaybackError(f'음성을 재생할 수 없습니다: {source.name}. {exc}') from exc

    def pause(self):
        if self._has_audio:
            self._mixer().music.pause()

    def resume(self):
        if self._has_audio:
            self._mixer().music.unpause()

    def stop(self):
        if self._pygame is not None and self._pygame.mixer.get_init() and self._has_audio:
            self._pygame.mixer.music.stop()
        self._has_audio = False

    def close(self):
        self.stop()
        if self._pygame is not None and self._owns_mixer and self._pygame.mixer.get_init():
            self._pygame.mixer.quit()
        self._owns_mixer = False


def temporary_face(expression='idle', elapsed=0., size=FRAME_SIZE):
    """Code-drawn, neutral test eyes on black; no fabricated voice or artwork."""
    frame = np.zeros((size, size, 3), np.uint8)
    scale = size / FRAME_SIZE
    def point(x, y):
        return int(round(x * scale)), int(round(y * scale))
    expression = str(expression).casefold()
    blink = elapsed % 4.0 > 3.8
    worry = any(word in expression for word in ('worr', 'concern', '걱정', '만류', 'shy', '수줍'))
    happy = any(word in expression for word in ('greet', 'hello', '인사', 'happy', 'accept', '수용'))
    urgent = any(word in expression for word in ('urgent', 'alert', '다급', '알림'))
    speaking = any(word in expression for word in ('speaking', '응답'))
    persuading = any(word in expression for word in ('persuad', '설득'))
    shy = any(word in expression for word in ('shy', '수줍'))
    for x in (104, 216):
        if blink:
            cv2.line(frame, point(x - 42, 151), point(x + 42, 151), (235, 244, 255), max(2, round(6 * scale)), cv2.LINE_AA)
        else:
            cv2.ellipse(frame, point(x, 151), point(47, 61), 0, 0, 360, (235, 244, 255), -1, cv2.LINE_AA)
            dx, dy = (10 if persuading else 0), (10 if shy else 0)
            cv2.circle(frame, point(x + dx, 163 + dy), round((18 if urgent else 23) * scale), (24, 32, 42), -1, cv2.LINE_AA)
            cv2.circle(frame, point(x - 7 + dx, 153 + dy), max(2, round(7 * scale)), (120, 235, 255), -1, cv2.LINE_AA)
    inner_y = 66 if worry else (91 if urgent else 78)
    left = (point(66, 83), point(138, inner_y))
    right = (point(182, inner_y), point(254, 70 if persuading else 83))
    for a, b in (left, right):
        cv2.line(frame, a, b, (190, 229, 245), max(2, round(5 * scale)), cv2.LINE_AA)
    if happy:
        cv2.ellipse(frame, point(160, 217), point(27, 14), 0, 0, 180, (130, 225, 245), max(2, round(3 * scale)), cv2.LINE_AA)
    elif speaking:
        opening = 6 + 8 * (.5 + .5 * math.sin(elapsed * 12))
        cv2.ellipse(frame, point(160, 231), point(20, opening), 0, 0, 360, (130, 225, 245), max(2, round(3 * scale)), cv2.LINE_AA)
    return frame


class ScenarioPlayer:
    """One manually selected cue at a time, with an independent scene timer.

    ``next()`` is an explicit operator action. Lines never advance themselves;
    wait cues never start a timer or infer an action. ``finish_timer()`` is the
    explicit rehearsal shortcut. ``stop()`` stops audio/timer and returns black.
    Narration duration controls a line by default. ``playback_end='longest'``
    keeps the complete video when it lasts longer than narration. Narration
    plays once; shorter video loops until narration ends. Video alone plays
    for one video duration, still/temporary content for ``duration_s``.
    All transport pauses freeze video, voice, and the timer.
    """
    def __init__(self, project, project_path, audio=None, clock=time.perf_counter):
        self.project, self.project_path = project, Path(project_path)
        self.audio = PygameAudio() if audio is None else audio
        self.clock = clock
        self.scenario_id = None
        self.cue_index = 0
        self.status = 'stopped'
        self.error = ''
        self.message = '시나리오와 장면을 선택하고 재생하세요.'
        self.elapsed = 0.
        self.timer_remaining = 0.
        self._timer_deadline = None
        self._timer_end_played = False
        self._pause_at = None
        self._pause_total = 0.
        self._resume_status = None
        self._cue_started = None
        self._duration = 0.
        self._active_media = None
        self._active_role = None
        self._audio_playing = False
        self._idle_sources = {}
        self._origin = self._raw_now()
        self._last_now = self._origin
        self._closed = False
        scenarios = self.project.get('scenarios', [])
        if scenarios:
            self.select_scenario(scenarios[0]['id'])

    def _raw_now(self, now=None):
        value = float(self.clock() if now is None else now)
        if not math.isfinite(value):
            raise ValueError('재생 시각이 올바르지 않습니다.')
        return value

    def _logical(self, raw):
        return (self._pause_at if self._pause_at is not None else raw) - self._pause_total

    @property
    def scenario(self):
        return next((item for item in self.project.get('scenarios', []) if item.get('id') == self.scenario_id), None)

    @property
    def cues(self):
        return self.scenario.get('cues', []) if self.scenario else []

    @property
    def current_cue(self):
        return self.cues[self.cue_index] if 0 <= self.cue_index < len(self.cues) else None

    @property
    def active_role(self):
        return self._active_role if self.status in ('playing', 'paused') else None

    @property
    def duration(self):
        return self._duration

    @property
    def timer_running(self):
        return self._timer_deadline is not None and self.timer_remaining > 0

    def _release_pause(self, raw):
        if self._pause_at is not None:
            self._pause_total += max(0., raw - self._pause_at)
            self._pause_at = None
        self._resume_status = None

    def _clear_active(self):
        self.audio.stop()
        self._audio_playing = False
        if self._active_media is not None:
            self._active_media.close()
        self._active_media = None
        self._active_role = None
        self._cue_started = None

    def _fail(self, exc):
        try:
            self._clear_active()
        except Exception:
            pass
        self._timer_deadline = None
        self.timer_remaining = 0.
        self._release_pause(self._raw_now())
        self.status = 'error'
        self.error = str(exc)
        self.message = '재생을 중지했습니다. ' + self.error
        return False

    def _asset(self, asset_id, kinds):
        from scenario_project import resolve_asset
        record = self.project.get('assets', {}).get(asset_id)
        if not isinstance(record, dict) or record.get('kind') not in kinds:
            raise PlaybackError('장면에 연결한 파일 종류가 올바르지 않습니다: ' + str(asset_id))
        return resolve_asset(self.project, self.project_path, asset_id)

    def select_scenario(self, scenario_id):
        if not any(item.get('id') == scenario_id for item in self.project.get('scenarios', [])):
            raise ValueError('시나리오를 찾을 수 없습니다: ' + str(scenario_id))
        self.stop()
        self.scenario_id, self.cue_index = scenario_id, 0
        self.message = '선택한 시나리오의 첫 장면을 재생하세요.'
        return True

    def select_cue(self, index):
        if type(index) is not int or not 0 <= index < len(self.cues):
            raise ValueError('장면 번호가 올바르지 않습니다.')
        raw = self._raw_now()
        self._release_pause(raw)
        self._clear_active()
        self.cue_index, self.elapsed = index, 0.
        self.status, self.error = 'stopped', ''
        self.message = '장면을 선택했습니다. 재생 버튼을 누르세요.'
        self.tick(raw)
        return True

    def play(self, index=None):
        if self._closed:
            return self._fail(PlaybackError('재생기가 닫혔습니다.'))
        if index is not None:
            self.select_cue(index)
        cue = self.current_cue
        if cue is None:
            return self._fail(PlaybackError('재생할 장면이 없습니다.'))
        raw = self._raw_now()
        self._release_pause(raw)
        self._clear_active()
        self.elapsed, self.error = 0., ''
        self.tick(raw)
        kind = cue.get('kind', 'line')
        if kind == 'wait':
            self.status = 'waiting'
            self.message = cue.get('text') or cue.get('title') or '사용자 행동 후 다음 장면을 눌러 주세요.'
            return True
        if kind not in ('line', 'timer_start', 'timer_end'):
            return self._fail(PlaybackError('지원하지 않는 장면 종류입니다: ' + str(kind)))
        if kind == 'timer_end' and (self._timer_deadline is None or self.timer_remaining > 0):
            self.status = 'waiting'
            self.message = '타이머 종료를 기다리거나 「리허설: 타이머 즉시 종료」를 누르세요.'
            return False
        media = None
        try:
            playback_end = cue.get('playback_end', 'narration')
            if playback_end not in ('narration', 'longest'):
                raise PlaybackError('장면 재생 종료 방식은 narration 또는 longest여야 합니다.')
            role = cue.get('role')
            if role not in ROLE_IDS:
                raise PlaybackError('발화 사물의 역할이 올바르지 않습니다.')
            video_id, audio_id = cue.get('video'), cue.get('audio')
            if video_id:
                media = ProjectionContent(self._asset(video_id, ('video', 'image')))
                media.frame(now=0.)
            audio_path = self._asset(audio_id, ('audio',)) if audio_id else None
            if audio_path is not None:
                duration = float(self.audio.duration(audio_path))
            elif media is not None and media.kind == 'video':
                duration = float(media.frame_count) / media.fps
            else:
                duration = float(cue.get('duration_s', 4.))
            if playback_end == 'longest' and media is not None and media.kind == 'video':
                duration = max(duration, float(media.frame_count) / media.fps)
            if not math.isfinite(duration) or duration <= 0:
                raise PlaybackError('장면 재생 시간은 0보다 큰 숫자여야 합니다.')
            timer_seconds = float(cue.get('timer_seconds', 600)) if kind == 'timer_start' else None
            if timer_seconds is not None and (not math.isfinite(timer_seconds) or timer_seconds <= 0):
                raise PlaybackError('타이머 시간은 0보다 큰 숫자여야 합니다.')
            if audio_path is not None:
                self.audio.play(audio_path)
                self._audio_playing = True
            # Take zero after loading files; decoding must not consume cue time.
            raw = self._raw_now()
            self._last_now = raw
            logical = self._logical(raw)
            self._active_media, self._active_role = media, role
            self._cue_started, self._duration = logical, duration
            if kind == 'timer_start':
                self._timer_deadline = logical + timer_seconds
                self.timer_remaining = timer_seconds
                self._timer_end_played = False
            elif kind == 'timer_end':
                self._timer_end_played = True
            self.status = 'playing'
            notes = []
            if not video_id:
                notes.append('임시 표정')
            if not audio_id:
                notes.append('음성 미등록 · 무음')
            self.message = '재생 중' + (' — ' + ' / '.join(notes) if notes else '')
            return True
        except Exception as exc:
            if media is not None and media is not self._active_media:
                media.close()
            return self._fail(exc)

    def next(self):
        if self.cue_index + 1 >= len(self.cues):
            self.stop()
            self.status = 'finished'
            self.message = '시나리오가 끝났습니다. 다시 시험하려면 첫 장면을 선택하세요.'
            return False
        return self.play(self.cue_index + 1)

    def pause(self):
        if self.status not in ('playing', 'waiting', 'stopped') or self._pause_at is not None:
            return False
        if self.status == 'stopped' and self._timer_deadline is None:
            return False
        raw = self._raw_now()
        self.tick(raw)
        self._resume_status = self.status
        try:
            if self._audio_playing:
                self.audio.pause()
        except Exception as exc:
            return self._fail(exc)
        self._pause_at, self.status = raw, 'paused'
        self.message = '영상·음성·타이머를 함께 일시정지했습니다.'
        return True

    def resume(self):
        if self._pause_at is None:
            return False
        before = self._resume_status or 'waiting'
        try:
            if self._audio_playing:
                self.audio.resume()
        except Exception as exc:
            return self._fail(exc)
        self._release_pause(self._raw_now())
        self.status = before
        self.message = '재생을 이어갑니다.' if before == 'playing' else '다음 장면을 기다립니다.'
        return True

    def stop(self):
        self._clear_active()
        self._pause_at, self._pause_total, self._resume_status = None, 0., None
        self._timer_deadline, self._timer_end_played = None, False
        self.timer_remaining, self.elapsed, self._duration = 0., 0., 0.
        self.status, self.error = 'stopped', ''
        self.message = '전체 중지: 영상과 음성을 끄고 타이머를 초기화했습니다.'
        return True

    def tick(self, now=None):
        raw = self._raw_now(now)
        self._last_now = raw
        logical = self._logical(raw)
        if self._timer_deadline is not None:
            self.timer_remaining = max(0., self._timer_deadline - logical)
        if self._cue_started is not None:
            self.elapsed = max(0., logical - self._cue_started)
        if self.status == 'playing' and self.elapsed >= self._duration:
            self.elapsed = self._duration
            self._clear_active()
            self.status = 'waiting'
            self.message = '대사 재생 완료. 다음 장면 또는 사용자 행동 완료를 눌러 주세요.'
        if (self._timer_deadline is not None and self.timer_remaining == 0 and
                not self._timer_end_played and self.status in ('waiting', 'stopped')):
            self.message = '타이머가 끝났습니다. 종료 안내 장면을 재생하세요.'
        return self.status

    def finish_timer(self):
        index = next((i for i, cue in enumerate(self.cues) if cue.get('kind') == 'timer_end'), None)
        if index is None:
            self.message = '이 시나리오에는 타이머 종료 장면이 없습니다.'
            return False
        self._release_pause(self._raw_now())
        self._timer_deadline = self._logical(self._raw_now())
        self.timer_remaining = 0.
        result = self.play(index)
        if result:
            self.message += ' — 리허설용 타이머 즉시 종료'
        return result

    def _idle_frame(self, role, logical):
        setting = self.project.get('idle', {}).get(role, {})
        asset_id = setting.get('video') if isinstance(setting, dict) else None
        if not asset_id:
            return temporary_face('idle', max(0., logical - self._origin))
        source = self._idle_sources.get(asset_id)
        if source is None:
            source = ProjectionContent(self._asset(asset_id, ('video', 'image')))
            source.frame(now=0.)
            self._idle_sources[asset_id] = source
        return source.frame(now=max(0., logical - self._origin))

    def frames(self, now=None):
        raw = self._raw_now(now)
        self.tick(raw)
        black = lambda: {role: np.zeros((FRAME_SIZE, FRAME_SIZE, 3), np.uint8) for role in ROLE_IDS}
        if self.status in ('stopped', 'finished', 'error') or self._closed:
            return black()
        try:
            logical = self._logical(raw)
            frames = {role: self._idle_frame(role, logical) for role in ROLE_IDS}
            if self._active_role is not None and self._cue_started is not None:
                if self._active_media is not None:
                    frames[self._active_role] = self._active_media.frame(now=self.elapsed)
                else:
                    frames[self._active_role] = temporary_face(self.current_cue.get('expression', 'idle'), self.elapsed)
            if self._timer_deadline is not None:
                value = int(math.ceil(self.timer_remaining))
                timer = f'{value // 60:02d}:{value % 60:02d}'
                frame = frames['clock'].copy()
                height, width = frame.shape[:2]
                font = cv2.FONT_HERSHEY_SIMPLEX
                scale = max(.2, min(width, height) / 320 * .8)
                thickness = max(1, int(min(width, height) / 160))
                (tw, th), baseline = cv2.getTextSize(timer, font, scale, thickness)
                x, y = max(0, (width - tw) // 2), max(th, height - baseline - 8)
                cv2.rectangle(frame, (max(0, x - 4), max(0, y - th - 4)), (min(width - 1, x + tw + 4), min(height - 1, y + baseline)), (0,) * frame.shape[2], -1)
                color = (230, 240, 255, 255) if frame.shape[2] == 4 else (230, 240, 255)
                cv2.putText(frame, timer, (x, y), font, scale, color, thickness, cv2.LINE_AA)
                frames['clock'] = frame
            return frames
        except Exception as exc:
            self._fail(exc)
            return black()

    def close(self):
        if self._closed:
            return
        self.stop()
        for source in self._idle_sources.values():
            source.close()
        self._idle_sources.clear()
        self.audio.close()
        self._closed = True
