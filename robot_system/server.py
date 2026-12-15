#!/usr/bin/env python3
"""Getting in Touch 로봇 서버 (파이썬 기본 라이브러리만, 설치 필요 없음).

  PC 시뮬레이터(본체):  http://localhost:8090/
  행동 고르기 (태블릿): http://<이 컴퓨터 IP>:8090/behaviors.html
  현장 조종기 (태블릿): http://<이 컴퓨터 IP>:8090/remote.html
  WebSocket 중계:       ws://<IP>:8090/ws?role=host|remote|output

메시지 흐름
  remote(태블릿)  -> host(PC)        : {"cmd":"look"|"aim"|"say"|"move"|"scene"|"halt"|"speed"|"vol"|"off"|"hello", ...}
  host            -> remote, output  : {"type":"state",...} 10Hz, {"type":"cue","event":"eyes"|"speak"|"end",...}
  host            -> 서버            : {"type":"servo","us":1642,"deg":12,"speed":13} 또는 {"type":"servo","off":true}
                                       → 라즈베리파이 tumbler 서버 POST /api/servo 로 전달
  서버            -> host            : {"type":"pi","enabled":..,"ok":..,"current":..,"deg":..,"msg":..}

실행: python3 server.py   (옵션: --port 8090 --pi http://git-pi.local:8000 --no-pi --invert --trim 0 --no-browser)
"""
import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time
import urllib.request
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from tools.prepare_web_media import web_path

ROOT = os.path.dirname(os.path.abspath(__file__))
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CENTER, US_PER_DEG = 1509, 1 / 0.09          # 디자인(robotsim.js)과 같은 값
SAFE_MIN, SAFE_MAX = 500, 2500               # tumbler 의 서보 한계 (±70° 요청으로 넓힘)

clients = {"host": set(), "remote": set(), "output": set()}

# 화면에서 맞춘 설정 (사물 각도, 좌우 방향, 정면 보정). 서버 폴더의 robot_config.json 에 저장.
CONFIG_PATH = os.path.join(ROOT, "robot_config.json")
config = {"invert": False, "trim": 0, "az": None}


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            config.update(json.load(f))
    except (OSError, ValueError):
        pass


def save_config():
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in config.items() if k != "camH"}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONFIG_PATH)


def config_msg():
    return json.dumps(dict(config, type="config"), ensure_ascii=False)


def apply_config(m):
    if "invert" in m:
        config["invert"] = bool(m["invert"])
    if "trim" in m:
        config["trim"] = max(-300, min(300, float(m["trim"])))
    if isinstance(m.get("az"), dict):
        az = config.get("az") or {}
        for k in ("pot", "cal", "tum", "alm"):
            if isinstance(m["az"].get(k), (int, float)):
                az[k] = max(-50, min(50, round(float(m["az"][k]), 1)))
        config["az"] = az
    if isinstance(m.get("pose"), dict):  # 3D 시뮬의 사물 거리(r)와 좌우 방향(yaw, 도)
        pose = config.get("pose") or {}
        for k, p in m["pose"].items():
            if k in ("pot", "cal", "tum", "alm") and isinstance(p, dict):
                q = dict(pose.get(k) or {})
                if isinstance(p.get("r"), (int, float)):
                    q["r"] = max(150, min(900, round(float(p["r"]))))
                if isinstance(p.get("yaw"), (int, float)):
                    q["yaw"] = round(float(p["yaw"]) % 360, 1)
                elif "yaw" in p and p["yaw"] is None:
                    q.pop("yaw", None)
                pose[k] = q
        config["pose"] = pose
    if isinstance(m.get("proj"), dict):  # 빔 맞추기: 사물별 앞면 네 점 (프로젝터 화면 비율 0~1, 왼위→오위→오아래→왼아래)
        proj = config.get("proj") or {}
        for k, pts in m["proj"].items():
            if k not in ("pot", "cal", "tum", "alm"):
                continue
            if pts is None:
                proj.pop(k, None)
                continue
            try:
                q = [[max(-0.5, min(1.5, round(float(x), 5))), max(-0.5, min(1.5, round(float(y), 5)))] for x, y in pts]
            except (TypeError, ValueError):
                continue
            if len(q) == 4:
                proj[k] = q
        config["proj"] = proj
    if isinstance(m.get("scene"), int) and 1 <= m["scene"] <= 9:  # 지금 고른 시나리오 탭 (출력 창의 기본 눈 켜고 끄기에 씀)
        config["scene"] = m["scene"]
    bridge.invert, bridge.trim = config["invert"], config["trim"]
    bridge.resend()
    save_config()
    broadcast(["host", "remote", "output"], config_msg())
lock = threading.Lock()


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


class WS:
    def __init__(self, rfile, wfile, role):
        self.r, self.w, self.role, self.wlock = rfile, wfile, role, threading.Lock()

    def send(self, text):
        data = text.encode("utf-8")
        n = len(data)
        head = bytes([0x81]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n))
        with self.wlock:
            self.w.write(head + data)
            self.w.flush()

    def recv(self):
        while True:
            h = self.r.read(2)
            if len(h) < 2:
                return None
            op, n = h[0] & 0x0F, h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", self.r.read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self.r.read(8))[0]
            mask = self.r.read(4) if h[1] & 0x80 else None
            data = bytearray(self.r.read(n))
            if mask:
                for i in range(n):
                    data[i] ^= mask[i % 4]
            if op == 0x8:
                return None
            if op == 0x9:
                with self.wlock:
                    self.w.write(bytes([0x8A, len(data)]) + data)
                    self.w.flush()
                continue
            if op in (0x1, 0x0):
                return data.decode("utf-8", "replace")


BEAM_ADDR = ("127.0.0.1", 7010)  # 팀원 투사 작업실(robot_bridge.py)이 받는 포트
_beam_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def beam_send(m):
    """우리 버튼(영상 재생/정지 등)을 팀원 투사 작업실로 보낸다. 영상 경로는 절대 경로로 바꿔서."""
    try:
        m = dict(m)
        if m.get("src"):
            rel = urllib.parse.unquote(str(m["src"]).split("?")[0]).lstrip("/")
            m["path"] = os.path.normpath(os.path.join(ROOT, rel))
        _beam_sock.sendto(json.dumps(m, ensure_ascii=False).encode("utf-8"), BEAM_ADDR)
    except (OSError, ValueError, TypeError):
        pass


def broadcast(roles, text, skip=None):
    with lock:
        targets = [c for r in roles for c in clients[r] if c is not skip]
    for c in targets:
        try:
            c.send(text)
        except OSError:
            pass


def announce():
    with lock:
        msg = json.dumps({"type": "clients", "hosts": len(clients["host"]), "remotes": len(clients["remote"]), "outputs": len(clients["output"])})
    broadcast(["host", "remote"], msg)


class PiBridge:
    """PC가 보낸 서보 목표를 파이 tumbler 서버(/api/servo)로 전달하고, 실제 위치를 읽어 PC에 알린다.

    tumbler 가 Nano 시리얼 포트를 쥐고 있으므로 시리얼을 직접 열지 않는다(열면 Nano가 리셋됨).
    목표는 가장 최근 것만 보낸다(밀린 명령은 버림). 속도는 바뀔 때만 보낸다(tumbler 가 저장함).
    """

    def __init__(self, base, invert=False, trim=0):
        self.base = base.rstrip("/") if base else None
        self.invert, self.trim = invert, trim
        self.want = None          # {"us":..,"speed":..} 또는 {"off":True}
        self.last_in = None
        self.sent_speed = None
        self.cv = threading.Condition()
        self.status = {"type": "pi", "enabled": bool(self.base), "ok": False, "url": self.base,
                       "checking": bool(self.base), "msg": "파이 확인 중" if self.base else "파이 연결 꺼짐"}
        if self.base:
            threading.Thread(target=self.sender, daemon=True).start()
            threading.Thread(target=self.poller, daemon=True).start()

    def to_us(self, deg_us):
        us = deg_us
        if self.invert:
            us = 2 * CENTER - us
        return int(max(SAFE_MIN, min(SAFE_MAX, round(us + self.trim))))

    def from_us(self, us):
        us = us - self.trim
        if self.invert:
            us = 2 * CENTER - us
        return round((us - CENTER) / US_PER_DEG, 1)

    def resend(self):
        """방향·보정을 바꾸면 마지막 목표를 새 설정으로 다시 보낸다."""
        if self.base and self.last_in:
            self.submit(self.last_in)

    def submit(self, m):
        if not self.base:
            return
        if not m.get("off") and self.status.get("controlId"):
            if not self.status["ok"] or m.get("controlId") != self.status["controlId"]:
                return
        self.last_in = m
        with self.cv:
            if m.get("off"):
                self.want = {"off": True}
            else:
                try:
                    self.want = {"us": self.to_us(float(m["us"])), "speed": int(max(1, min(40, int(m.get("speed", 13)))))}
                except (KeyError, TypeError, ValueError):
                    return
            self.cv.notify()

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read() or b"{}")

    def sender(self):
        while True:
            with self.cv:
                while self.want is None:
                    self.cv.wait()
                w, self.want = self.want, None
            try:
                if w.get("off"):
                    self.call("/api/servo", {"off": True})
                    self.sent_speed = None
                else:
                    if w["speed"] != self.sent_speed:
                        self.call("/api/servo", {"speed": w["speed"]})
                        self.sent_speed = w["speed"]
                    self.call("/api/servo", {"us": w["us"]})
            except Exception as e:  # 연결 안 됨: 다음 명령 때 다시
                self.sent_speed = None
                self.set(ok=False, msg=f"보내기 실패: {e}")
                time.sleep(0.3)

    def poller(self):
        last_objs = 0
        while True:
            try:
                st = self.call("/api/state")
                if not isinstance(st, dict) or not {"current", "target", "center"} <= st.keys():
                    raise ValueError("파이 장치의 상태 형식이 아닙니다")
                cur = st.get("current")
                cfg = st.get("settings") or {}
                kw = dict(ok=True, msg="연결됨", current=cur, target=st.get("target"),
                          deg=self.from_us(cur) if isinstance(cur, (int, float)) else None,
                          cam={"invert": bool(cfg.get("invert", True)), "upf": cfg.get("us_per_frame", 520)})
                if time.time() - last_objs > 3:   # tumbler 에 저장된 사물 위치(펄스)
                    last_objs = time.time()
                    try:
                        objs = self.call("/api/objects").get("objects") or []
                        kw["objects"] = [{"key": o.get("key"), "name": o.get("name"), "pulse": o.get("pulse"),
                                          "deg": self.from_us(o["pulse"]) if isinstance(o.get("pulse"), (int, float)) else None}
                                         for o in objs]
                    except Exception:
                        pass
                self.set(**kw)
            except Exception as e:
                self.set(ok=False, msg=f"응답 없음: {e}", current=None, deg=None)
            time.sleep(0.25)

    def set(self, **kw):
        if "ok" in kw:
            kw["checking"] = False
        changed = any(self.status.get(k) != v for k, v in kw.items())
        self.status.update(kw)
        if changed or kw.get("ok"):
            broadcast(["host"], json.dumps(self.status))


bridge = PiBridge(None)


class MjpegRelay:
    """파이 카메라 영상(tumbler /stream, MJPEG)을 한 번만 받아서 여러 화면에 나눠 준다.
    받는 화면이 없으면 연결을 끊어 파이 부담을 줄인다."""

    def __init__(self, url):
        self.url, self.frame, self.seq, self.viewers = url, None, 0, 0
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
        while True:
            with self.cv:
                if self.viewers <= 0:
                    self.running = False
                    self.frame = None
                    return
            try:
                with urllib.request.urlopen(self.url, timeout=5) as r:
                    buf = b""
                    while True:
                        chunk = r.read(16384)
                        if not chunk:
                            break
                        buf += chunk
                        a = buf.find(b"\xff\xd8")
                        b = buf.find(b"\xff\xd9", a + 2) if a >= 0 else -1
                        while a >= 0 and b >= 0:
                            with self.cv:
                                self.frame, self.seq = buf[a:b + 2], self.seq + 1
                                self.cv.notify_all()
                            buf = buf[b + 2:]
                            a = buf.find(b"\xff\xd8")
                            b = buf.find(b"\xff\xd9", a + 2) if a >= 0 else -1
                        if len(buf) > 4_000_000:
                            buf = b""
                        with self.cv:
                            if self.viewers <= 0:
                                break
            except Exception:
                time.sleep(1.5)

    def wait(self, seq, timeout=5):
        with self.cv:
            self.cv.wait_for(lambda: self.seq != seq, timeout=timeout)
            return self.frame, self.seq



VIDEO_EXT = (".mp4", ".webm", ".mov", ".m4v")
OBJ_WORDS = [("pot", ("화분", "plant", "pot")), ("cal", ("캘린더", "달력", "calendar")),
             ("tum", ("텀블러", "tumbler", "cup")), ("alm", ("알람", "시계", "clock", "alarm"))]


def list_videos():
    """videos/ 폴더의 영상 목록.
    이름 규칙: "[S2-1L] 캘린더_....mp4" (S번호-순서, L/R 선택) 또는 "1_이름.mp4".
    표시는 "S2-1L 캘린더"처럼 짧게, 시나리오 → 순서 → L/R 로 정렬."""
    import re
    from urllib.parse import quote
    d = os.path.join(ROOT, "videos")
    out = []
    if os.path.isdir(d):
        for f in os.listdir(d):
            if not f.lower().endswith(VIDEO_EXT):
                continue
            import unicodedata
            stem = unicodedata.normalize("NFC", f)
            while stem.lower().endswith(VIDEO_EXT):
                stem = os.path.splitext(stem)[0]
            low = stem.lower()
            obj = next((k for k, ws in OBJ_WORDS if any(w in low for w in ws)), None)
            objname = {"pot": "화분", "cal": "캘린더", "tum": "텀블러", "alm": "알람시계"}.get(obj, "")
            m = re.match(r"\s*\[?\s*s\s*(\d+)(?:\s*-\s*(\d+)\s*([lr])?)?\s*\]?", stem, re.I)
            if m:
                scen, sub, side = int(m.group(1)), int(m.group(2)) if m.group(2) else 999, (m.group(3) or "").upper()
                tag = "S%d" % scen + ("-%d%s" % (sub, side) if sub != 999 else "")
                title = (tag + " " + objname).strip()
            else:
                m2 = re.match(r"\s*(\d+)", stem)
                scen, sub, side, title = (int(m2.group(1)) if m2 else 0), 999, "", stem
            out.append({"file": f, "src": "videos/" + quote(f), "scen": scen, "obj": obj, "title": title,
                        "name": stem, "_k": (scen, sub, side, stem)})
    out.sort(key=lambda x: x.pop("_k"))
    # 표정 (videos/face): 기본 이미지, 깜박, 눈 왼쪽/오른쪽, 도깨비불 — 반복 재생
    fd = os.path.join(d, "face")
    if os.path.isdir(fd):
        import unicodedata
        kinds = [("basic", "기본"), ("blink", "깜박"), ("left", "왼쪽 보기"), ("right", "오른쪽 보기"), ("smile", "웃음")]
        order = {"pot": 0, "cal": 1, "tum": 2, "alm": 3}
        faces = []
        for f in os.listdir(fd):
            low = unicodedata.normalize("NFC", f).lower()
            if not low.endswith(VIDEO_EXT + (".jpg", ".jpeg", ".png")):
                continue
            obj = next((k for k, ws in OBJ_WORDS if any(w in low for w in ws)), None)
            objname = {"pot": "화분", "cal": "캘린더", "tum": "텀블러", "alm": "알람시계"}.get(obj, "")
            ki = next((i for i, (k, _) in enumerate(kinds) if k in low), 9)
            title = (objname + " " + kinds[ki][1]).strip() if ki < 9 and objname else os.path.splitext(unicodedata.normalize("NFC", f))[0]
            faces.append({"file": f, "src": "videos/face/" + quote(f), "scen": "face", "obj": obj, "title": title, "kind": kinds[ki][0] if ki < 9 else "",
                          "loop": not low.endswith((".jpg", ".jpeg", ".png")) and ki < 9,
                          "_k": (order.get(obj, 9), ki, low)})
        faces.sort(key=lambda x: x.pop("_k"))
        out += faces
    return out

speaker_cam = None

# 사람 표정 인식(FER+). PC 시뮬레이터가 켜면 스피커 카메라를 읽어 결과를 본체 화면으로 보낸다.
from emotion import EmotionWatcher, PcCam
pc_cam = PcCam()  # 이 PC 카메라 (/cam/pc, 표정 인식과 함께 씀)
emotion_watch = EmotionWatcher(lambda: speaker_cam, lambda text: broadcast(["host"], text), pc=pc_cam)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # 브라우저 탭을 닫거나 새로고침하면 연결이 끊기는 건 정상이라 조용히 넘긴다
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def guess_type(self, path):
        if str(path).endswith((".mjs", ".js")):
            return "text/javascript"
        return super().guess_type(path)

    def translate_path(self, path):
        # 정적 파일만 교체한다. 작업실 UDP 명령은 원래 경로를 그대로 사용한다.
        return web_path(super().translate_path(path))

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/info":
            host, port = self.server.server_address
            body = json.dumps({"ips": [] if host == "127.0.0.1" else lan_ips(), "port": port, "pi": bridge.status}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path == "/api/videos":
            body = json.dumps({"videos": list_videos()}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path == "/cam/speaker":
            return self.mjpeg(speaker_cam)
        if u.path == "/cam/pc":
            return self.mjpeg(pc_cam)
        if u.path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            return self.websocket(parse_qs(u.query).get("role", ["remote"])[0])
        return super().do_GET()

    def websocket(self, role):
        if role not in clients:
            role = "remote"
        key = self.headers["Sec-WebSocket-Key"]
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        super(SimpleHTTPRequestHandler, self).end_headers()
        ws = WS(self.rfile, self.wfile, role)
        with lock:
            clients[role].add(ws)
        print(f"[연결] {role} {self.client_address[0]}")
        announce()
        try:
            ws.send(config_msg())
            if role == "host":
                ws.send(json.dumps(bridge.status))
        except OSError:
            pass
        try:
            while True:
                msg = self.recv_safe(ws)
                if msg is None:
                    break
                if role == "host":
                    if msg.startswith('{"type":"config"'):
                        try:
                            m = json.loads(msg)
                            apply_config(m)
                            if "scene" in m:
                                beam_send({"type": "scene", "scene": m["scene"]})
                        except (ValueError, TypeError):
                            pass
                        continue
                    if msg.startswith('{"type":"emotion"'):
                        try:
                            em = json.loads(msg)
                            emotion_watch.set(em.get("on"), em.get("cam"))
                        except ValueError:
                            pass
                        continue
                    if msg.startswith('{"type":"servo"'):
                        try:
                            bridge.submit(json.loads(msg))
                        except ValueError:
                            pass
                        continue
                    broadcast(["remote", "output"], msg)
                    if msg.startswith('{"type":"video"'):
                        try:
                            beam_send(json.loads(msg))
                        except ValueError:
                            pass
                else:
                    if role == "output" and msg.startswith('{"type":"claim"'):
                        # 출력 창은 하나만: 새로 연 창이 맡고, 예전 창은 쉬게 한다 (소리 두 번 방지)
                        broadcast(["output"], json.dumps({"type": "output-takeover"}), skip=ws)
                        continue
                    if role == "output" and msg.startswith('{"type":"config"'):
                        try:
                            m = json.loads(msg)
                            apply_config({"proj": m.get("proj")} if isinstance(m.get("proj"), dict) else {})
                        except (ValueError, TypeError):
                            pass
                        continue
                    broadcast(["host"], msg)
        finally:
            with lock:
                clients[role].discard(ws)
                host_left = role == "host" and not clients["host"]
            if host_left:
                emotion_watch.set(False)  # 본체 화면이 닫히면 표정 인식도 쉰다
            print(f"[종료] {role} {self.client_address[0]}")
            announce()
            self.close_connection = True

    def mjpeg(self, relay):
        if relay is None:
            self.send_error(404, "no camera")
            return
        relay.join()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Connection", "close")
            self.end_headers()
            seq, last = -1, time.time()
            while True:
                frame, seq2 = relay.wait(seq)
                if frame is None or seq2 == seq:
                    if time.time() - last > 6:  # 파이 영상이 멈추면 끊어서 브라우저가 다시 붙게 한다
                        break
                    continue
                last = time.time()
                seq = seq2
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                self.wfile.flush()
        except (OSError, ValueError):
            pass
        finally:
            relay.leave()
            self.close_connection = True

    @staticmethod
    def recv_safe(ws):
        try:
            return ws.recv()
        except (OSError, ValueError, struct.error):
            return None


def resolve_once(url, fallback_ip="192.168.0.115"):
    """윈도우는 git-pi.local 을 찾는 데 요청마다 5~8초 걸려서, 시작할 때 한 번만 IP로 바꿔 둔다."""
    u = urlparse(url)
    host = u.hostname or ""
    if not host or host.replace(".", "").isdigit() or host == "localhost":
        return url
    try:
        ip = socket.getaddrinfo(host, u.port or 80, socket.AF_INET)[0][4][0]
    except OSError:
        ip = fallback_ip if host == "git-pi.local" else None
        if ip:
            print(f"  [!] {host} 를 못 찾아서 {ip} 로 연결해요")
    return url.replace(host, ip, 1) if ip else url


# ---- 팀원 뎁스 시스템 연결: projection_bridge 가 보내는 UDP(기본 7000) 외곽선 패킷을 출력 창으로 넘긴다.
# 카메라 좌표 → 프로젝터 좌표 변환(homography_camera_to_projector)은 팀원 보정 파일에서 읽는다.
PROJ_CALIB_CANDIDATES = ["proj_calib.json", "projector_calibration.json", "calibration.json"]


def load_cam_homography(path=None):
    paths = [path] if path else [os.path.join(ROOT, n) for n in PROJ_CALIB_CANDIDATES]
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            H = d.get("homography_camera_to_projector")
            if H and len(H) == 3:
                ps = d.get("projector_size") or d.get("projector") or None
                return {"H": H, "proj_size": ps, "file": os.path.basename(p)}
        except (OSError, ValueError, TypeError):
            continue
    return None


depth_state = {"at": 0.0, "count": 0}


def depth_listener(port):
    import time as _t
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sk.bind(("127.0.0.1", port))
    except OSError as e:
        print(f"  뎁스 연결:      UDP {port} 를 못 열었어요 ({e}) · 다른 프로그램이 쓰는 중일 수 있어요")
        return
    last = 0.0
    while True:
        try:
            data, _ = sk.recvfrom(65535)
            pkt = json.loads(data.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(pkt, dict) or pkt.get("schema") != "gemini_td_projection":
            continue
        targets = pkt.get("targets") if pkt.get("version", 1) >= 2 else ([pkt["target"]] if pkt.get("target") else [])
        now = _t.time()
        depth_state.update(at=now, count=len(targets or []))
        if now - last < 0.1:  # 최대 10Hz
            continue
        last = now
        broadcast(["output"], json.dumps({"type": "surfaces", "reason": pkt.get("reason"), "targets": [
            {"label": t.get("label"), "contours": t.get("contours"), "center_uv": t.get("center_uv")} for t in (targets or [])]},
            ensure_ascii=False))


def main():
    global bridge
    on_pi = socket.gethostname().startswith("git-pi")
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--pi", default="http://127.0.0.1:8000" if on_pi else "http://git-pi.local:8000", help="tumbler 서버 주소")
    ap.add_argument("--no-pi", action="store_true", help="파이 없이 화면만")
    ap.add_argument("--invert", action="store_true", help="좌우 반대 (보통은 PC 화면 > 카메라 > 맞추기에서 설정)")
    ap.add_argument("--trim", type=float, default=None, help="정면 보정 µs (보통은 PC 화면에서 설정)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--depth-port", type=int, default=0, help="팀원 뎁스 프로그램 UDP 포트 (0 이면 끔)")
    ap.add_argument("--proj-calib", default=None, help="팀원 카메라→프로젝터 보정 json 경로")
    args = ap.parse_args()
    if not args.no_pi:
        args.pi = resolve_once(args.pi)
    load_config()
    if args.invert:
        config["invert"] = True
    if args.trim is not None:
        config["trim"] = args.trim
    bridge = PiBridge(None if args.no_pi else args.pi, invert=config["invert"], trim=config["trim"])
    global speaker_cam
    if not args.no_pi:
        speaker_cam = MjpegRelay(args.pi.rstrip("/") + "/stream")
    camH = load_cam_homography(args.proj_calib)
    if camH:
        config["camH"] = camH
    if args.depth_port:
        threading.Thread(target=depth_listener, args=(args.depth_port,), daemon=True).start()
    srv = Server(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    print("=" * 60)
    print(" Getting in Touch 로봇 서버 실행 중 (끄려면 Ctrl+C)")
    print(f"  PC 시뮬레이터:  http://localhost:{args.port}/")
    for ip in lan_ips():
        print(f"  행동 고르기:    http://{ip}:{args.port}/behaviors.html")
        print(f"  현장 조종기:    http://{ip}:{args.port}/remote.html")
    print(f"  파이 서보:      {'끔 (--no-pi)' if args.no_pi else args.pi + '/api/servo'}"
          + (" · 좌우 반대" if config["invert"] else "") + (" · 정면 보정 %+gµs" % config["trim"] if config["trim"] else ""))
    print("=" * 60)
    if not args.no_browser and not on_pi:
        threading.Timer(0.8, lambda: webbrowser.open(f"http://localhost:{args.port}/home.html")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
