#!/usr/bin/env bash
# 一键启动（Linux / macOS）
set -e
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
  . .venv/bin/activate
  pip install -q -r requirements.txt
else
  . .venv/bin/activate
fi
exec python run.py "$@"
