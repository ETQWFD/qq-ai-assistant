#!/usr/bin/env bash
# 启动本地小模型（不需要任何 Key）。已在跑就直接返回。
# 用法：bash scripts/local_llm.sh [模型路径]
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${QQ_LOCAL_PORT:-8090}"
MODEL="${1:-${QQ_LOCAL_MODEL:-$HOME/llm/qwen.gguf}}"

if curl -s -m 2 "http://127.0.0.1:${PORT}/health" | grep -q '"ok"'; then
  echo "本地模型已在运行：http://127.0.0.1:${PORT}/v1"
  exit 0
fi
if [ ! -f "$MODEL" ]; then
  echo "模型文件不存在：$MODEL"
  echo "下载：huggingface-cli download Qwen/Qwen2.5-1.5B-Instruct-GGUF qwen2.5-1.5b-instruct-q4_k_m.gguf --local-dir ~/llm"
  exit 1
fi
QQ_LOCAL_MODEL="$MODEL" QQ_LOCAL_PORT="$PORT" nohup python3 -m app.local_llm \
  >> data/logs/local_llm.log 2>&1 &
echo "本地模型已启动，首次加载约 5 秒：http://127.0.0.1:${PORT}/v1"
