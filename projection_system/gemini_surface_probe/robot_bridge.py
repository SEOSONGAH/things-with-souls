"""로봇 시뮬레이터(robot/server.py) 버튼 → 이 투사 작업실 연결.

우리 시뮬레이터에서 영상 버튼을 누르면 server.py 가 UDP 127.0.0.1:7010 으로 명령을 보낸다.
여기서는 그 영상을 해당 역할(화분·캘린더·알람시계·텀블러)의 프레임으로 갈아 끼우고,
소리는 pygame 으로 따로 재생한다. 위치·외곽선·앞면 보정은 이 작업실의 것을 그대로 쓴다.

평소(우리 영상이 없을 때)는 각 사물에 우리 기본 깜박임 눈 영상을 반복한다.
시나리오 1 탭일 때는 화분 눈을 끈다.
"""
import json
import os
import socket
import time
from pathlib import Path

import cv2
import numpy as np

PORT = 7010
OBJ_TO_ROLE = {'pot': 'plant', 'cal': 'calendar', 'alm': 'clock', 'tum': 'tumbler'}
FACE_NAME = {'plant': '화분', 'calendar': '캘린더', 'clock': '알람시계', 'tumbler': '텀블러'}
KEY = np.array([60, 126, 254], np.float32)  # 우리 영상의 파란 배경(RGB)
_HERE = Path(__file__).resolve()
# 저장소 안(things-with-souls/robot_system) 또는 옆 폴더(../robot) 중 있는 쪽
ROBOT_DIR = next((d for d in (_HERE.parents[2] / 'robot_system', _HERE.parents[3] / 'robot') if (d / 'server.py').exists()),
                 _HERE.parents[2] / 'robot_system')
CACHE = Path(__file__).resolve().parent / 'robot_audio_cache'


def key_out(rgb):
    """파란 배경을 검정으로 (빔에서는 검정 = 빛 없음)."""
    f = rgb.astype(np.float32)
    def cbcr(c):
        return np.stack([c[..., 0] * -.169 + c[..., 1] * -.331 + c[..., 2] * .5,
                         c[..., 0] * .5 + c[..., 1] * -.419 + c[..., 2] * -.081], -1)
    d = np.linalg.norm(cbcr(f / 255.) - cbcr(KEY[None, None] / 255.), axis=-1)
    a = np.clip((d - .10) / .12, 0, 1)
    f[..., 2] = np.minimum(f[..., 2], np.maximum(f[..., 0], f[..., 1]) + 20 * a)
    return (f * a[..., None]).clip(0, 255).astype(np.uint8)


class Clip:
    def __init__(self, path, loop, size, audio=None):
        self.cap = cv2.VideoCapture(str(path))
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.
        self.count = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.loop, self.size, self.audio = loop, size, audio
        self.t0, self.paused_at, self.idx, self.last, self.done = time.monotonic(), None, -1, None, False

    def elapsed(self):
        return (self.paused_at or time.monotonic()) - self.t0

    def pause(self):
        if self.paused_at is None:
            self.paused_at = time.monotonic()
            if self.audio: self.audio.pause()

    def resume(self):
        if self.paused_at is not None:
            self.t0 += time.monotonic() - self.paused_at
            self.paused_at = None
            if self.audio: self.audio.unpause()

    def frame(self):
        want = int(self.elapsed() * self.fps)
        if self.count and want >= self.count:
            if self.loop:
                self.t0 = time.monotonic(); want = 0
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0); self.idx = -1
                if self.audio: self.audio.restart()
            else:
                self.done = True
                return self.last
        if want < self.idx:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, want); self.idx = want - 1
        while self.idx < want:
            ok, bgr = self.cap.read()
            if not ok:
                if self.loop:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0); self.idx = -1; self.t0 = time.monotonic()
                    if self.audio: self.audio.restart()
                    return self.last
                self.done = True
                return self.last
            self.idx += 1
            if self.idx >= want - 1:
                rgb = cv2.cvtColor(cv2.resize(bgr, (self.size, self.size), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
                self.last = key_out(rgb)
        return self.last

    def close(self):
        self.cap.release()
        if self.audio: self.audio.stop()


class Audio:
    """mp4 의 소리를 wav 로 한 번 뽑아 두고 pygame 채널로 재생."""
    def __init__(self, path):
        self.channel = None
        wav = self._wav(Path(path))
        if wav is None:
            return
        import pygame
        if not pygame.mixer.get_init():
            pygame.mixer.init()
        self.sound = pygame.mixer.Sound(str(wav))
        self.channel = self.sound.play()

    @staticmethod
    def _wav(src):
        try:
            import av, wave
            CACHE.mkdir(exist_ok=True)
            out = CACHE / (str(abs(hash((str(src), src.stat().st_mtime_ns)))) + '.wav')
            if out.exists():
                return out
            with av.open(str(src)) as box:
                if not box.streams.audio:
                    return None
                rs = av.AudioResampler(format='s16', layout='stereo', rate=44100)
                with wave.open(str(out), 'wb') as w:
                    w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
                    for frame in box.decode(audio=0):
                        for f in rs.resample(frame) or []:
                            w.writeframes(f.to_ndarray().tobytes())
            return out
        except Exception as exc:
            print('robot_bridge audio:', exc, flush=True)
            return None

    def pause(self):
        if self.channel: self.channel.pause()

    def unpause(self):
        if self.channel: self.channel.unpause()

    def restart(self):
        if self.channel:
            self.channel.stop(); self.channel = self.sound.play()

    def stop(self):
        if self.channel: self.channel.stop()


class RobotBridge:
    def __init__(self, size=320):
        self.size = size
        self.active = {}   # role -> Clip (우리 시나리오/표정 영상)
        self.idle = {}     # role -> Clip (기본 깜박임 눈)
        self.scene = 1
        self.plant_awake = False  # 시나리오 1: 화분 영상이 한 번 나온 뒤부터 화분 눈을 켠다
        self.sock = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(('127.0.0.1', PORT)); s.setblocking(False)
            self.sock = s
        except OSError as exc:
            print('robot_bridge: UDP %d 를 열지 못했습니다: %s' % (PORT, exc), flush=True)
        self._load_scene()

    def _load_scene(self):
        try:
            self.scene = int(json.loads((ROBOT_DIR / 'robot_config.json').read_text(encoding='utf-8')).get('scene') or 1)
        except Exception:
            pass

    def _idle_clip(self, role):
        if role not in self.idle:
            path = ROBOT_DIR / 'videos' / 'face' / (FACE_NAME[role] + '_blink.mp4')
            self.idle[role] = Clip(path, True, self.size) if path.exists() else None
        return self.idle[role]

    def poll(self):
        if self.sock is None:
            return
        for _ in range(32):
            try:
                raw, _ = self.sock.recvfrom(65536)
            except (BlockingIOError, OSError):
                return
            try:
                self.handle(json.loads(raw.decode('utf-8')))
            except Exception as exc:
                print('robot_bridge:', exc, flush=True)

    def handle(self, m):
        if m.get('type') == 'scene':
            self.scene = int(m.get('scene') or 1); self.plant_awake = False; return
        if m.get('type') != 'video':
            return
        act = m.get('action')
        if act == 'play' and m.get('path'):
            role = OBJ_TO_ROLE.get(m.get('obj'))
            if role is None:
                return
            for r in list(self.active):  # 한 번에 하나만 (소리 겹침 방지)
                self.active.pop(r).close()
            path = m['path']
            if path.lower().endswith(('.jpg', '.jpeg', '.png')):
                img = cv2.imread(path)
                if img is not None:
                    c = Clip.__new__(Clip); c.cap = cv2.VideoCapture(); c.audio = None; c.done = False; c.loop = True
                    c.last = key_out(cv2.cvtColor(cv2.resize(img, (self.size, self.size)), cv2.COLOR_BGR2RGB))
                    c.frame = lambda c=c: c.last; c.pause = c.resume = lambda: None
                    self.active[role] = c
                return
            self.active[role] = Clip(path, bool(m.get('loop')), self.size, Audio(path))
            if role == 'plant': self.plant_awake = True
        elif act == 'pause':
            for c in self.active.values(): c.pause()
        elif act == 'loop':
            for c in self.active.values(): c.loop = bool(m.get('loop'))
        elif act == 'stop':
            for r in list(self.active): self.active.pop(r).close()

    def apply(self, frames):
        """작업실 프레임(역할 → RGB) 위에 우리 영상을 덮어쓴다."""
        self.poll()
        out = dict(frames)
        for role in FACE_NAME:
            clip = self.active.get(role)
            if clip is not None:
                f = clip.frame()
                if clip.done and not clip.loop and clip.paused_at is None:
                    self.active.pop(role).close()  # 끝나면 다시 기본 눈
                    clip = None
                elif f is not None:
                    out[role] = f
                    continue
            if role == 'plant' and self.scene == 1 and not self.plant_awake:
                out[role] = np.zeros((self.size, self.size, 3), np.uint8)
                continue
            idle = self._idle_clip(role)
            if idle is not None:
                f = idle.frame()
                if f is not None:
                    out[role] = f
        return out
