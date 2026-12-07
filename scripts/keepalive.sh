#!/usr/bin/env bash
# 24 小时守着 QQ 助手：进程掉了就拉起来（Linux/macOS 通用）
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${QQ_PORT:-45348}"
LLM_PORT="${QQ_LOCAL_PORT:-8090}"
while true; do
  # 本地小模型掉了也一起拉起来（没配 Key 时它就是大脑）
  if ! curl -fsS "http://127.0.0.1:${LLM_PORT}/health" >/dev/null 2>&1; then
    bash scripts/local_llm.sh >/dev/null 2>&1 || true
  fi
  if ! curl -fsS "http://127.0.0.1:${PORT}/api/meta" >/dev/null 2>&1; then
    echo "[keepalive] $(date '+%F %T') 启动 QQ 助手"
    python3 run.py --no-browser >> data/logs/keepalive.log 2>&1
    echo "[keepalive] $(date '+%F %T') 进程退出，3 秒后重试"
  fi
  sleep 3
done
