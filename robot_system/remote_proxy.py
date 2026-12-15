#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""맥에서 보조 화면(remote.html)을 localhost 주소로 열기 위한 중계.

브라우저는 localhost 가 아닌 http 주소에서는 마이크(음성 입력)를 막는다.
이 파일은 맥의 localhost:8091 로 들어온 연결을 시연 PC 의 8090 으로 그대로 넘긴다.
사용: python3 remote_proxy.py <시연 PC 주소>  →  http://localhost:8091/remote.html
"""
import socket
import sys
import threading

LOCAL_PORT = 8091


def pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


def main():
    if len(sys.argv) < 2:
        sys.exit("사용: python3 remote_proxy.py <시연 PC 주소> [포트=8090]")
    host = sys.argv[1].strip()
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8090
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", LOCAL_PORT))
    srv.listen(32)
    print(f"보조 화면: http://localhost:{LOCAL_PORT}/remote.html  (시연 PC {host}:{port})")
    print("이 창을 닫으면 연결이 끊겨요.")
    while True:
        c, _ = srv.accept()
        try:
            u = socket.create_connection((host, port), timeout=5)
            u.settimeout(None)
        except OSError as e:
            print("시연 PC 에 연결하지 못했어요:", e)
            c.close()
            continue
        threading.Thread(target=pipe, args=(c, u), daemon=True).start()
        threading.Thread(target=pipe, args=(u, c), daemon=True).start()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
