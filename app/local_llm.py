"""本地小模型服务：给插件一个不花钱、不联网、不要 Key 的「大脑」。

默认加载 Qwen2.5-1.5B-Instruct（Q4_K_M），暴露 OpenAI 兼容的
`/v1/chat/completions`，所以插件里只要把接口地址填 http://127.0.0.1:8090/v1
就能直接用它，不需要改任何代码。

启动：python -m app.local_llm      （或 scripts/local_llm.sh）
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

MODEL_PATH = os.getenv("QQ_LOCAL_MODEL", str(Path.home() / "llm" / "qwen.gguf"))
N_CTX = int(os.getenv("QQ_LOCAL_CTX", "4096"))
N_THREADS = int(os.getenv("QQ_LOCAL_THREADS", "2"))
NAME = os.getenv("QQ_LOCAL_NAME", "qwen2.5-1.5b-instruct")

app = FastAPI(title="QQ Assistant Local LLM")
_llm: Any = None


def model():
    global _llm
    if _llm is None:
        from llama_cpp import Llama
        _llm = Llama(model_path=MODEL_PATH, n_ctx=N_CTX, n_threads=N_THREADS,
                     n_batch=256, verbose=False, chat_format=None)
    return _llm


class ChatBody(BaseModel):
    model: str | None = None
    messages: list[dict] = []
    temperature: float = 0.8
    max_tokens: int = 512
    stream: bool = False


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": NAME, "object": "model", "owned_by": "local"}]}


@app.post("/v1/chat/completions")
def chat(body: ChatBody):
    started = time.perf_counter()
    messages = [{"role": m.get("role", "user"), "content": m.get("content", "")}
                for m in body.messages if isinstance(m, dict)]
    try:
        out = model().create_chat_completion(
            messages=messages,
            temperature=max(0.1, min(1.5, body.temperature)),
            max_tokens=max(32, min(1024, body.max_tokens)),
        )
    except Exception as exc:  # 模型没下载完 / 内存不足
        return JSONResponse({"error": {"message": f"{type(exc).__name__}: {exc}"}}, status_code=500)
    text = (out.get("choices") or [{}])[0].get("message", {}).get("content", "")
    usage = out.get("usage") or {}
    return {
        "id": f"chatcmpl-local-{int(time.time() * 1000)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": NAME,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": usage,
        "latency_ms": int((time.perf_counter() - started) * 1000),
    }


@app.get("/health")
def health():
    return {"ok": Path(MODEL_PATH).exists(), "model": MODEL_PATH, "loaded": _llm is not None}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("QQ_LOCAL_PORT", "8090")),
                log_level="warning")
