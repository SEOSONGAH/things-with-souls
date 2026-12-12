#!/usr/bin/env python3
"""가짜 tumbler 서버 (파이 없이 시험용). python3 fake_tumbler.py → :8000
POST /api/servo {us}|{speed}|{off}, GET /api/state, GET /api/objects, GET /stream(MJPEG, Pillow 있으면 그림).
펌웨어와 같은 움직임(20ms 틱)."""
import io, json, math, threading, time
try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None
OBJS = [{"key": "pot", "name": "화분", "pulse": 1876}, {"key": "calendar", "name": "캘린더", "pulse": 1631},
        {"key": "tumbler", "name": "텀블러", "pulse": 1376}, {"key": "alarm", "name": "알람시계", "pulse": 1142}]
COL = {"pot": (95, 143, 103), "calendar": (240, 240, 236), "tumbler": (73, 86, 94), "alarm": (225, 228, 230)}
def frame():
    W, H = 480, 360
    if Image is None:
        return None
    im = Image.new("RGB", (W, H), (58, 54, 50)); d = ImageDraw.Draw(im)
    d.rectangle([0, 220, W, H], fill=(120, 96, 72))
    for o in OBJS:  # invert=True: 펄스가 작을수록 오른쪽
        x = W * (0.5 + (o["pulse"] - S["current"]) / (-520))
        if -60 < x < W + 60:
            d.rectangle([x - 32, 140, x + 32, 230], fill=COL[o["key"]])
            d.rectangle([x - 38, 132, x + 38, 236], outline=(80, 220, 120), width=2)
            d.text((x - 36, 118), o["key"] + " 0.9", fill=(80, 220, 120))
    b = io.BytesIO(); im.save(b, "JPEG", quality=70); return b.getvalue()
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
S = {"current": 1509, "target": 1509, "speed": 20, "vel": 0.0, "off": False, "log": []}
def loop():
    while True:
        if not S["off"]:
            r = S["target"] - S["current"]; b = math.sqrt(2 * abs(r)); v = min(S["speed"], b); w = v if r > 0 else -v
            S["vel"] += max(-1, min(1, w - S["vel"]))
            if abs(r) < 1: S["current"] = S["target"]; S["vel"] = 0
            else: S["current"] += S["vel"]
        time.sleep(0.02)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, o):
        b = json.dumps(o).encode(); self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith("/api/objects"):
            return self.out({"home": 1509, "objects": OBJS})
        if self.path.startswith("/stream"):
            self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=f"); self.end_headers()
            try:
                while True:
                    j = frame()
                    if j:
                        self.wfile.write(b"--f\r\nContent-Type: image/jpeg\r\n\r\n" + j + b"\r\n"); self.wfile.flush()
                    time.sleep(1 / 15)
            except OSError:
                return
        self.out({"current": round(S["current"]), "target": S["target"], "speed": S["speed"], "min": 900, "max": 2100, "center": 1509,
                  "settings": {"invert": True, "us_per_frame": 520}})
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); m = json.loads(self.rfile.read(n) or b"{}")
        S["log"].append(m); print("POST", m, flush=True)
        if m.get("off"): S["off"] = True
        if "speed" in m: S["speed"] = int(m["speed"])
        if "us" in m: S["target"] = max(900, min(2100, int(m["us"]))); S["off"] = False
        self.out({"target": S["target"], "speed": S["speed"]})
threading.Thread(target=loop, daemon=True).start()
ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
