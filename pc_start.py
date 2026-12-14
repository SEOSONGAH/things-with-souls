"""Windows launcher for the projection workbench and the local robot simulator."""
import argparse
from ipaddress import IPv4Address
import os
from pathlib import Path
import secrets
import sys
import threading
import webbrowser

REPO = Path(__file__).resolve().parent
PROBE = REPO / 'projection_system' / 'gemini_surface_probe'
sys.path[:0] = [str(REPO / 'robot_system'), str(PROBE)]
os.environ.setdefault('YOLO_OFFLINE', 'true')
os.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')
os.environ.setdefault('MPLCONFIGDIR', str(REPO / 'projection_system' / '.runtime' / 'mpl'))

import server
from scenario_console import ScenarioConsole


class PCServer(server.Server):
    # Avoid a second program receiving part of the requests on Windows.
    allow_reuse_address = False


def pi_base(args):
    if args.no_pi:
        return None
    if args.pi:
        return f'http://{args.pi}:8000'
    # Resolve once for fast polling on Windows. On failure keep the hostname
    # so the poller can retry without contacting an old, possibly reassigned IP.
    return server.resolve_once('http://git-pi.local:8000', fallback_ip=None)


def main():
    parser = argparse.ArgumentParser(description='로봇 시뮬레이터와 테이블 투사 작업실')
    parser.add_argument('--lan', action='store_true', help='같은 네트워크의 태블릿 접속 허용')
    pi = parser.add_mutually_exclusive_group()
    pi.add_argument('--pi', type=IPv4Address, metavar='IP', help='git-pi.local 대신 사용할 파이 IPv4 주소')
    pi.add_argument('--no-pi', action='store_true', help='파이 연결 없이 PC에서만 리허설')
    parser.add_argument('--no-browser', action='store_true', help='브라우저 직접 열기')
    args = parser.parse_args()
    host, port = ('0.0.0.0' if args.lan else '127.0.0.1'), 8090
    url = f'http://127.0.0.1:{port}/'
    try:
        service = PCServer((host, port), server.Handler)
    except OSError as exc:
        print(f'포트 {port}을 열 수 없습니다. 실행 중인 시뮬레이터를 확인하세요.\n{exc}')
        return 1
    with service:
        server.load_config()
        os.chdir(PROBE)
        console = ScenarioConsole()
        if console.robot.sock is None:
            console.close()
            print('작업실 연결 포트 7010을 사용할 수 없습니다. 기존 투사 작업실을 먼저 종료하세요.')
            return 1
        base = pi_base(args)
        server.bridge = server.PiBridge(base, invert=server.config["invert"], trim=server.config["trim"])
        if base:
            # Ignore servo targets retained by older pages across a server restart.
            server.bridge.status['controlId'] = secrets.token_hex(8)
            server.speaker_cam = server.MjpegRelay(base + '/stream')
        mode = f'파이 {base}' if base else '파이 연결 꺼짐'
        if not base:
            console._select_page(console.rehearsal_tab)
        width = min(1440, console.root.winfo_screenwidth() - 64)
        height = min(1180, console.root.winfo_screenheight() - 144)
        console.root.geometry(f'{width}x{height}+20+20')
        console.root.title(f'테이블 투사 작업실 · 로봇 시뮬레이터 연결 · {mode}')
        console.status.set('브라우저에서 사물과 영상 또는 표정을 선택하세요. 작업실 창을 닫으면 서버도 종료됩니다.')
        server.bridge.status['workbench'] = True
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            print(f'시뮬레이터  {url}\n{mode} · 작업실 창을 닫으면 서버도 종료됩니다.')
            if args.lan:
                for ip in server.lan_ips():
                    print(f'태블릿  http://{ip}:{port}/behaviors.html  http://{ip}:{port}/remote.html')
            if not args.no_browser:
                def open_simulator():
                    with server.lock:
                        has_host = bool(server.clients['host'])
                    if not has_host:
                        webbrowser.open(url)
                console.root.after(2000, open_simulator)
            return console.run()
        finally:
            service.shutdown()
            thread.join()
            if not console.closed:
                console.close()


if __name__ == '__main__':
    raise SystemExit(main())
