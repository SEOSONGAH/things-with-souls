"""사람 표정 인식 (FER+). 26_Interaction-Sensing 의 emotion_recognition/emotion_cam.py 와 같은 방식:
OpenCV Haar 로 얼굴을 찾고, FER+ ONNX 모델로 8가지 감정 확률을 낸다.
스피커 카메라 영상(server.py 의 MjpegRelay)이나 이 PC 카메라(PcCam)를 읽어 결과를 PC 시뮬레이터로 보낸다.
cv2 는 투사 작업실 가상환경에 이미 있다. 없거나 모델 파일이 없으면 오류만 알리고 조용히 쉰다."""
import json
import os
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(ROOT, "demo", "emotion", "emotion-ferplus-8.onnx")
LABELS = ["neutral", "happiness", "surprise", "sadness", "anger", "disgust", "fear", "contempt"]
KO = {"neutral": "무표정", "happiness": "행복", "surprise": "놀람", "sadness": "슬픔",
      "anger": "화남", "disgust": "혐오", "fear": "두려움", "contempt": "경멸"}


class PcCam:
    """이 PC 에 달린 카메라를 한 번만 열어 화면 미리보기(/cam/pc)와 표정 인식에 나눠 준다.
    server.py 의 MjpegRelay 와 쓰는 법이 같다(join/leave/wait). 보는 곳이 없으면 카메라를 놓는다."""

    def __init__(self, index=0, fps=12, width=960):
        self.index, self.gap, self.width = index, 1.0 / fps, width
        self.frame, self.seq, self.viewers = None, 0, 0
        self.cv = threading.Condition()
        self.running = False

    def join(self):
        with self.cv:
            self.viewers += 1
            if not self.running:
                self.running = True
                threading.Thread(target=self.pump, daemon=True).start()

    def leave(self):
        with self.cv:
            self.viewers -= 1

    def pump(self):
        cap = None
        try:
            import cv2
            while True:
                with self.cv:
                    if self.viewers <= 0:
                        return
                t0 = time.time()
                if cap is None:
                    cap = cv2.VideoCapture(self.index)
                ok, bgr = cap.read() if cap.isOpened() else (False, None)
                if not ok:
                    cap.release()
                    cap = None
                    time.sleep(1)
                    continue
                if bgr.shape[1] > self.width:  # 큰 화면은 줄여서 가볍게
                    k = float(self.width) / bgr.shape[1]
                    bgr = cv2.resize(bgr, None, fx=k, fy=k)
                ok, jpg = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok:
                    with self.cv:
                        self.frame, self.seq = jpg.tobytes(), self.seq + 1
                        self.cv.notify_all()
                time.sleep(max(0, self.gap - (time.time() - t0)))
        except Exception:
            pass
        finally:
            if cap is not None:
                cap.release()
            with self.cv:
                self.running = False
                self.frame = None

    def wait(self, seq, timeout=5):
        with self.cv:
            self.cv.wait_for(lambda: self.seq != seq, timeout=timeout)
            return self.frame, self.seq


class EmotionWatcher:
    def __init__(self, get_relay, send, fps=5, pc=None):
        self.get_relay, self.send, self.gap, self.pc = get_relay, send, 1.0 / fps, pc
        self.on, self.thread, self.lock, self.cam = False, None, threading.Lock(), "speaker"

    def set(self, on, cam=None):
        """cam: 'speaker' = 파이 스피커 카메라, 'pc' = 이 PC 에 달린 카메라"""
        with self.lock:
            self.on = bool(on)
            self.cam = "pc" if cam == "pc" else "speaker"
            if self.on and (self.thread is None or not self.thread.is_alive()):
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()

    def say(self, **m):
        m["type"] = "emotion"
        try:
            self.send(json.dumps(m, ensure_ascii=False))
        except Exception:
            pass

    def run(self):
        try:
            import cv2
            import numpy as np
            if not os.path.isfile(MODEL):
                raise RuntimeError("모델 파일이 없어요 (demo/emotion/emotion-ferplus-8.onnx)")
            # 한글 경로에서도 열리게 파일을 직접 읽어서 넘긴다
            with open(MODEL, "rb") as f:
                net = cv2.dnn.readNetFromONNX(np.frombuffer(f.read(), np.uint8))
            det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
            if det.empty():
                raise RuntimeError("얼굴 검출기(Haar)를 열지 못했어요")
        except Exception as exc:  # cv2 없음, 모델 없음 등
            self.on = False
            self.say(error=str(exc))
            return
        relay, seq, smooth, lost = None, 0, None, 0
        try:
            while self.on:
                t0 = time.time()
                # 스피커 카메라(파이 영상 중계) 또는 이 PC 카메라. 둘 다 JPEG 한 장씩 받는다
                want = self.pc if self.cam == "pc" else self.get_relay()
                if want is not relay:
                    if relay is not None:
                        relay.leave()
                    relay, seq = want, 0
                    if relay is not None:
                        relay.join()
                if relay is None:
                    self.say(ok=True, cam=False)
                    time.sleep(1)
                    continue
                frame, seq2 = relay.wait(seq, timeout=2)
                if frame is None or seq2 == seq:
                    self.say(ok=True, cam=False)
                    continue
                seq = seq2
                img = cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_GRAYSCALE)
                if img is None:
                    continue
                faces = det.detectMultiScale(img, 1.2, 5, minSize=(60, 60))
                if len(faces):
                    x, y, w, h = max(faces, key=lambda b: b[2] * b[3])  # 가장 큰 얼굴
                    pad = int(0.1 * w)
                    crop = img[max(0, y - pad):min(img.shape[0], y + h + pad), max(0, x - pad):min(img.shape[1], x + w + pad)]
                    net.setInput(cv2.resize(crop, (64, 64)).astype(np.float32).reshape(1, 1, 64, 64))
                    out = net.forward()[0]
                    e = np.exp(out - out.max())
                    probs = e / e.sum()
                    smooth = probs if smooth is None else 0.6 * smooth + 0.4 * probs  # 흔들림 줄이기
                    top = int(np.argmax(smooth))
                    lost = 0
                    self.say(ok=True, cam=True, face=True, label=LABELS[top], ko=KO[LABELS[top]],
                             probs=[round(float(p), 3) for p in smooth],
                             box=[round(float(v), 4) for v in (x / img.shape[1], y / img.shape[0], w / img.shape[1], h / img.shape[0])])
                else:
                    lost += 1
                    if lost > 3:
                        smooth = None
                    self.say(ok=True, cam=True, face=False)
                time.sleep(max(0, self.gap - (time.time() - t0)))
        except Exception as exc:
            self.on = False
            self.say(error=str(exc))
        finally:
            if relay is not None:
                relay.leave()
