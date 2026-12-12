#!/usr/bin/env bash
# 맥/리눅스/라즈베리파이: ./start.sh   (파이 없이: ./start.sh --no-pi)
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
if [ -z "$PY" ]; then echo "파이썬3가 필요해요."; exit 1; fi
exec "$PY" server.py "$@"
