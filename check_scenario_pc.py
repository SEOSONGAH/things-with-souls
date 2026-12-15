"""Offline post-setup check for the filming PC. Run after prepare_robot_frames.py.

Uses private loopback ports, a temporary WAV cache and SDL's dummy audio driver.
No camera, Pi, projector, browser, user configuration or running server is needed.
"""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import select
import socket
import struct
import sys
import tempfile
import threading
from urllib.parse import unquote
import wave

sys.dont_write_bytecode = True
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
ROOT = Path(__file__).resolve().parent
ROBOT = ROOT / "robot_system"
sys.path[:0] = [str(ROBOT), str(ROOT / "projection_system" / "gemini_surface_probe")]
import numpy as np
import server
import robot_bridge as rb

SILENT = {"S2-1L", "S2-1R", "S2-6", "S2-7L", "S2-7R", "S3-3L", "S3-3R"}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


class TestBridge(rb.RobotBridge):
    def _load_scene(self):
        self.scene = 2  # All four idle faces. Never read robot_config.json.


def get_json(address, path):
    conn = http.client.HTTPConnection(*address, timeout=5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        check(response.status == 200, f"{path} returned HTTP {response.status}")
        return json.loads(response.read())
    finally:
        conn.close()


def handshake(ws):
    key = base64.b64encode(os.urandom(16))
    host, port = ws.getpeername()
    ws.sendall(
        f"GET /ws?role=host HTTP/1.1\r\nHost: {host}:{port}\r\n".encode()
        + b"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
        + b"Sec-WebSocket-Key: " + key + b"\r\n\r\n"
    )
    expected = base64.b64encode(hashlib.sha1(key + server.GUID.encode()).digest()).decode()
    with ws.makefile("rb") as reader:
        check(reader.readline().startswith(b"HTTP/1.1 101 "), "WebSocket upgrade failed")
        headers = http.client.parse_headers(reader)
        check(headers["Sec-WebSocket-Accept"] == expected, "WebSocket key mismatch")


def command(ws, bridge, action, **fields):
    msg = dict(type="video", action=action, **fields)
    data = json.dumps(msg, separators=(",", ":")).encode()
    mask = os.urandom(4)
    length = bytes([128 + len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data))
    ws.sendall(b"\x81" + length + mask + bytes(v ^ mask[i % 4] for i, v in enumerate(data)))
    check(select.select([bridge.sock], [], [], 5)[0], f"Missing UDP command for {msg}")
    bridge.poll()


def check_cache(clip, name):
    check(clip and isinstance(clip.frames, np.memmap) and clip.fps == 24,
          f"Missing 24 fps frame cache for {name}. Run prepare_robot_frames.py first.")


def check_audio(clip, item):
    name = item["file"]
    check(clip.audio and clip.audio.channel is not None and clip.audio.sound.get_length() > 0,
          f"Audio did not reach the dummy mixer for {name}")
    # The bridge extracted this embedded track into the empty temporary cache.
    path = rb.Audio._wav(ROBOT / unquote(item["src"]))
    check(path and path.parent == rb.CACHE, f"No WAV for {name}")
    with wave.open(str(path), "rb") as wav:
        check((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (2, 2, 44100),
              f"Unexpected WAV format for {name}")
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        check(samples.size == 2 * wav.getnframes() > 0, f"Empty or truncated WAV for {name}")
        return bool(samples.any())


def verify(address, bridge):
    info = get_json(address, "/api/info")
    check(info["port"] == address[1] and info["pi"]["enabled"] is False, "Unexpected server mode")
    videos = get_json(address, "/api/videos")["videos"]
    scenarios = [v for v in videos if v["scen"] in (1, 2, 3)]
    check(len({v["src"] for v in videos}) == len({v["title"] for v in videos}) == len(videos) == 43,
          "Expected 43 unique files and titles. Check for missing files or duplicate S1-4 aliases.")
    check(len(scenarios) == 22 and sum(v["scen"] == "face" for v in videos) == 21,
          "Expected 22 scenario clips and 21 face assets (17 + 4 smile clips)")
    check(any(v["title"] == "S1-4 캘린더" and v["scen"] == 1 and v["obj"] == "cal" for v in videos),
          "Missing S1-4 calendar entry")
    shape = (bridge.size, bridge.size, 3)
    idle = bridge.apply({})
    for role in rb.FACE_NAME:
        clip = bridge.idle.get(role)
        check_cache(clip, role)
        check(idle[role].shape == shape and (clip.frames[0, :134].min(axis=2) > 190).sum() > 120,
              f"Missing upper white outline on idle {role}")

    audible = paused = 0
    silent = set()
    with socket.create_connection(address, timeout=5) as ws:
        handshake(ws)
        for item in videos:
            obj = item["obj"] or "pot"  # Flame effect can target any role.
            role, name = rb.OBJ_TO_ROLE[obj], item["file"]
            command(ws, bridge, "play", src=item["src"], obj=obj, loop=False)
            check(set(bridge.active) == {role}, f"Wrong role or missing clip for {name}")
            clip = bridge.active[role]
            check_cache(clip, name)
            frame = bridge.apply({})[role]
            check(frame is clip.last and frame.shape == shape and not clip.done, f"No frame for {name}")
            if item["title"] == "S2-6 알람시계":
                check((clip.frames[0, 70:104].min(axis=2) > 200).sum() > 200, "Missing S2-6 eyebrows")
            if item["scen"] != "face":
                if check_audio(clip, item):
                    audible += 1
                else:
                    silent.add(item["title"].split()[0])
            if not clip.still:
                command(ws, bridge, "pause")
                check(clip.paused_at is not None, f"Pause failed for {name}")
                paused += 1
            command(ws, bridge, "stop")
            check(not bridge.active, f"Stop failed for {name}")
    check(audible == 15 and silent == SILENT, f"Unexpected audio: {audible} audible, silent {sorted(silent)}")
    check(paused == 39, f"Expected 39 MP4s, got {paused}")
    print("PASS HTTP + WebSocket -> UDP | 43 cached assets at 24 fps | 4 idle outlines | "
          "22 scenarios (15 with sound, 7 silent) | 21 faces | 39 pauses, 43 stops | Pi off, dummy audio")


def main():
    server.bridge = server.PiBridge(None)
    server.lan_ips = lambda: []
    rb.PORT = 0
    with tempfile.TemporaryDirectory() as tmp, server._beam_sock, \
            server.Server(("127.0.0.1", 0), server.Handler) as httpd:
        rb.CACHE = Path(tmp) / "audio"
        server.CONFIG_PATH = str(Path(tmp) / "config.json")
        bridge = TestBridge()
        check(bridge.sock is not None, "Cannot bind local UDP test socket")
        server.BEAM_ADDR = bridge.sock.getsockname()
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            verify(httpd.server_address, bridge)
        finally:
            httpd.shutdown()
            thread.join()
            bridge.close()
            if "pygame" in sys.modules:
                sys.modules["pygame"].mixer.quit()


if __name__ == "__main__":
    main()
