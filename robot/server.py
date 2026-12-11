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

ROOT = os.path.dirname(os.path.abspath(__file__))
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CENTER, US_PER_DEG = 1509, 1 / 0.09          # 디자인(robotsim.js)과 같은 값
SAFE_MIN, SAFE_MAX = 900, 2100               # tumbler 의 서보 한계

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
        json.dump(config, f, ensure_ascii=False, indent=1)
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
    bridge.invert, bridge.trim = config["invert"], config["trim"]
    bridge.resend()
    save_config()
    broadcast(["host", "remote"], config_msg())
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
        self.status = {"type": "pi", "enabled": bool(self.base), "ok": False, "url": self.base, "msg": "아직 확인 전"}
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


speaker_cam = None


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

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/info":
            body = json.dumps({"ips": lan_ips(), "port": self.server.server_address[1], "pi": bridge.status}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path == "/cam/speaker":
            return self.mjpeg(speaker_cam)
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
                            apply_config(json.loads(msg))
                        except (ValueError, TypeError):
                            pass
                        continue
                    if msg.startswith('{"type":"servo"'):
                        try:
                            bridge.submit(json.loads(msg))
                        except ValueError:
                            pass
                        continue
                    broadcast(["remote", "output"], msg)
                else:
                    broadcast(["host"], msg)
        finally:
            with lock:
                clients[role].discard(ws)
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
            seq = -1
            while True:
                frame, seq2 = relay.wait(seq)
                if frame is None or seq2 == seq:
                    continue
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
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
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
        threading.Timer(0.8, lambda: webbrowser.open(f"http://localhost:{args.port}/")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
