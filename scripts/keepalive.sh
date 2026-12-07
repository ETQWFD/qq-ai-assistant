#!/usr/bin/env bash
# 24 小时守着 QQ 助手：进程掉了就拉起来（Linux/macOS 通用）
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${QQ_PORT:-45348}"
while true; do
  if ! curl -fsS "http://127.0.0.1:${PORT}/api/meta" >/dev/null 2>&1; then
    echo "[keepalive] $(date '+%F %T') 启动 QQ 助手"
    python3 run.py --no-browser >> data/logs/keepalive.log 2>&1
    echo "[keepalive] $(date '+%F %T') 进程退出，3 秒后重试"
  fi
  sleep 3
done
