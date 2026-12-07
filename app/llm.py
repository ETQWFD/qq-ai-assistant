"""OpenAI 兼容大模型客户端（豆包 / DeepSeek / OpenAI / Ollama 均可）。"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .persona import PRESET_MAP


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    text: str
    latency_ms: int
    model: str
    offline: bool = False


def _normalize_base(base: str) -> str:
    base = (base or "").strip().rstrip("/")
    if not base:
        return "https://ark.cn-beijing.volces.com/api/v3"
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    if not base.endswith("/chat/completions"):
        base = base + "/chat/completions"
    return base


class LLMClient:
    def __init__(self, cfg, persona) -> None:
        self.cfg = cfg
        self.persona = persona

    @property
    def ready(self) -> bool:
        return bool(self.cfg.api_key and self.cfg.model)

    @property
    def free_ready(self) -> bool:
        return bool(not self.ready and getattr(self.cfg, "free_fallback", False))

    def _messages(self, history: list[dict], text: str, images: list[str],
                  memory_context: str = "") -> list[dict]:
        from .persona import build_system_prompt

        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": build_system_prompt(self.persona, memory_context=memory_context)}
        ]
        msgs.extend(history)
        if images:
            content: list[dict[str, Any]] = [
                {"type": "text", "text": text or "看看这张图。"}
            ]
            for url in images[:4]:
                content.append({"type": "image_url", "image_url": {"url": url}})
            msgs.append({"role": "user", "content": content})
        else:
            msgs.append({"role": "user", "content": text})
        return msgs

    async def chat(self, text: str, history: list[dict] | None = None,
                   images: list[str] | None = None,
                   memory_context: str = "") -> LLMResult:
        started = time.perf_counter()
        images = images or []
        if not self.ready:
            if self.free_ready:
                try:
                    return await self._free_chat(text, history or [], images, memory_context)
                except Exception:
                    pass
            return self._offline(text)

        model = self.cfg.vision_model if (images and self.cfg.vision_model) else self.cfg.model
        payload = {
            "model": model,
            "messages": self._messages(history or [], text, images, memory_context),
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
        }
        last_error = ""
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=self.cfg.timeout) as client:
                    resp = await client.post(_normalize_base(self.cfg.base_url),
                                             json=payload, headers=headers)
                if resp.status_code >= 400:
                    last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                    if resp.status_code in (401, 403, 404):
                        break
                    continue
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    last_error = "接口返回为空 choices"
                    continue
                msg = choices[0].get("message") or {}
                content = msg.get("content")
                if isinstance(content, list):
                    content = "".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                text_out = (content or "").strip()
                if not text_out:
                    last_error = "模型返回了空文本"
                    continue
                cost = int((time.perf_counter() - started) * 1000)
                return LLMResult(text=text_out, latency_ms=cost, model=model)
            except Exception as exc:  # 网络/超时/解析
                last_error = f"{type(exc).__name__}: {exc}"
                await asyncio.sleep(0.4 * (attempt + 1))
        # 主接口挂了（本地模型没启动 / Key 失效 / 超时）→ 换成免密钥公共模型顶一下
        if self.free_ready:
            try:
                return await self._free_chat(text, history or [], [], memory_context)
            except Exception:
                pass
        raise LLMError(last_error or "未知错误")

    async def _free_chat(self, text: str, history: list[dict], images: list[str],
                         memory_context: str) -> LLMResult:
        """免密钥公共模型：不需要 Key，代价是内容会经过第三方，可在面板关掉。"""
        started = time.perf_counter()
        url = getattr(self.cfg, "free_url", "https://text.pollinations.ai/openai")
        payload = {
            "model": "openai",
            "messages": self._messages(history, text, [], memory_context),
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "stream": False,
        }
        last = ""
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=max(30.0, self.cfg.timeout)) as client:
                    resp = await client.post(url, json=payload,
                                             headers={"Content-Type": "application/json"})
                if resp.status_code >= 400:
                    last = f"HTTP {resp.status_code}: {resp.text[:160]}"
                    continue
                data = resp.json()
                choices = data.get("choices") or []
                msg = (choices[0].get("message") if choices else {}) or {}
                out = (msg.get("content") or "").strip()
                if out:
                    cost = int((time.perf_counter() - started) * 1000)
                    return LLMResult(text=out, latency_ms=cost, model="free-public")
                last = "返回空文本"
            except Exception as exc:
                last = f"{type(exc).__name__}: {exc}"
                await asyncio.sleep(0.5 * (attempt + 1))
        raise LLMError(last or "免密钥模型不可用")

    def _offline(self, text: str) -> LLMResult:
        """没有配置 Key 时的离线演示回复，保证开箱即可看到完整链路。"""
        preset = PRESET_MAP.get(self.persona.preset_id, PRESET_MAP["warm"])
        snippet = (text or "").strip().replace("\n", " ")[:24]
        tail = f"你说的「{snippet}」我记下了。" if snippet else "我在听。"
        reply = f"{preset['sample']}\n\n（离线演示：尚未配置模型 API Key，{tail}）"
        return LLMResult(text=reply, latency_ms=3, model="offline-demo", offline=True)

    async def test(self) -> dict:
        started = time.perf_counter()
        if not self.cfg.api_key:
            if self.free_ready:
                try:
                    r = await self._free_chat("用一句不超过 15 个字的话跟我打个招呼。", [], [], "")
                    return {"ok": True, "message": r.text[:80], "model": "free-public",
                            "latency_ms": int((time.perf_counter() - started) * 1000)}
                except Exception as exc:
                    return {"ok": False, "message": f"免密钥模型不可用：{exc}"[:160], "latency_ms": 0}
            return {"ok": False, "message": "尚未填写 API Key", "latency_ms": 0}
        try:
            result = await self.chat("用一句不超过 15 个字的话跟我打个招呼。")
        except LLMError as exc:
            return {"ok": False, "message": str(exc)[:200], "latency_ms": 0}
        return {
            "ok": True,
            "message": result.text[:80],
            "model": result.model,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }
