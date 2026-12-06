"""消息大脑：事件 → 意图过滤 → 人格化回复 → 语音/表情/分段发送。"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any

from ..config import store
from ..llm import LLMClient, LLMError
from ..media import StickerLibrary, TTSEngine, file_to_base64_uri, image_to_data_uri
from .onebot import OneBotClient

HELP_TEXT = (
    "【QQ 助手 · 普通聊天模式】\n"
    "直接跟我说话就行，我会按设定的人格回你。\n"
    "/重置 清空这段对话的记忆\n"
    "/人格 看看我现在是谁\n"
    "/帮助 再看一遍这段话"
)

_SPLIT_RE = re.compile(r"(?<=[。！？!?…~\n])")


@dataclass
class Stats:
    received: int = 0
    replied: int = 0
    failed: int = 0
    voice_sent: int = 0
    images_seen: int = 0
    total_latency_ms: int = 0
    started_at: float = 0.0
    last_event_at: float = 0.0
    recent: deque = field(default_factory=lambda: deque(maxlen=40))

    def snapshot(self) -> dict:
        avg = int(self.total_latency_ms / self.replied) if self.replied else 0
        return {
            "received": self.received,
            "replied": self.replied,
            "failed": self.failed,
            "voice_sent": self.voice_sent,
            "images_seen": self.images_seen,
            "avg_latency_ms": avg,
            "uptime_sec": int(time.time() - self.started_at) if self.started_at else 0,
            "last_event_at": self.last_event_at,
            "recent": list(self.recent),
        }


class Brain:
    def __init__(self, log, on_activity=None) -> None:
        self.log = log                      # (level, msg) -> None
        self.on_activity = on_activity      # (dict) -> None
        self.stats = Stats()
        self.sessions: dict[str, deque] = {}
        self._seen: OrderedDict[str, float] = OrderedDict()
        self.tts = TTSEngine()
        self.client: OneBotClient | None = None

    # ------------------------------------------------------------------ #
    def attach(self, client: OneBotClient) -> None:
        self.client = client
        self.stats.started_at = time.time()

    def clear_session(self, key: str | None = None) -> int:
        if key is None:
            n = len(self.sessions)
            self.sessions.clear()
            return n
        return 1 if self.sessions.pop(key, None) is not None else 0

    # ------------------------------------------------------------------ #
    async def handle(self, payload: dict) -> None:
        if payload.get("post_type") != "message":
            return
        cfg = store.load()
        client = self.client
        if client is None:
            return

        msg_type = payload.get("message_type")
        user_id = str(payload.get("user_id") or "")
        self_id = str(payload.get("self_id") or client.state.self_id)
        if not user_id or user_id == self_id:
            return

        msg_id = str(payload.get("message_id") or "")
        if msg_id:
            if msg_id in self._seen:
                return
            self._seen[msg_id] = time.time()
            if len(self._seen) > 500:
                self._seen.popitem(last=False)

        segments = payload.get("message")
        if isinstance(segments, str):
            segments = [{"type": "text", "data": {"text": segments}}]
        if not isinstance(segments, list):
            segments = []

        text, images, at_me = self._parse(segments, self_id)
        group_id = str(payload.get("group_id") or "")

        # ---------------- 准入控制 ---------------- #
        if msg_type == "group":
            if not cfg.qq.groups_enabled:
                return
            if cfg.qq.group_need_at and not at_me:
                return
        elif msg_type == "private":
            if not cfg.qq.private_enabled:
                return
        else:
            return

        if cfg.qq.whitelist:
            allowed = {str(x).strip() for x in cfg.qq.whitelist if str(x).strip()}
            if user_id not in allowed and group_id not in allowed:
                return

        text = text.strip()
        if not text and not images:
            return

        self.stats.received += 1
        self.stats.last_event_at = time.time()
        if images:
            self.stats.images_seen += len(images)

        sender = (payload.get("sender") or {}).get("card") or \
                 (payload.get("sender") or {}).get("nickname") or user_id
        target = {"type": "group" if msg_type == "group" else "private",
                  "id": group_id or user_id}
        session_key = f"group:{group_id}:{user_id}" if msg_type == "group" else f"private:{user_id}"
        self.log("info", f"[{msg_type}] {sender}: {text[:40] or '[图片]'}")
        self._activity({
            "dir": "in", "who": str(sender), "text": text[:80] or "[图片]",
            "target": target["type"], "at": time.time(),
        })

        # ---------------- 内置指令 ---------------- #
        if text in ("/重置", "重置", "/reset"):
            self.clear_session(session_key)
            await self._safe_send(target, [{"type": "text", "data": {"text": "好，刚刚聊的我先忘掉，我们重新开始。"}}])
            return
        if text in ("/人格", "/人格设定"):
            from ..persona import PRESET_MAP
            preset = PRESET_MAP.get(cfg.persona.preset_id, {})
            await self._safe_send(target, [{"type": "text", "data": {
                "text": f"我现在是「{preset.get('name', '自定义')}」，叫我 {cfg.persona.nickname} 就好。"}}])
            return
        if text in ("/帮助", "/help", "帮助"):
            await self._safe_send(target, [{"type": "text", "data": {"text": HELP_TEXT}}])
            return

        if not text:
            text = "（对方发来一张图片，没有配文字）"

        # ---------------- 生成回复 ---------------- #
        delay = max(0, cfg.qq.reply_delay_ms) / 1000
        if delay:
            await asyncio.sleep(min(delay, 3.0))

        vision_images: list[str] = []
        if images and cfg.capability.image_understand:
            for url in images[:2]:
                data_uri = await image_to_data_uri(url)
                if data_uri:
                    vision_images.append(data_uri)

        history = self._history(session_key)
        llm = LLMClient(cfg.ai, cfg.persona)
        started = time.perf_counter()
        try:
            result = await llm.chat(text, history=history, images=vision_images)
        except LLMError as exc:
            self.stats.failed += 1
            self.log("error", f"模型调用失败：{exc}")
            await self._safe_send(target, [{"type": "text", "data": {
                "text": "我这边模型接口刚刚没接上，稍等一下再跟我说一句好不好？"}}])
            return

        latency = int((time.perf_counter() - started) * 1000)
        self._remember(session_key, text, result.text, cfg.ai.history_turns)

        # ---------------- 组装发送 ---------------- #
        try:
            if cfg.capability.voice_reply and self._roll(cfg.capability.voice_probability):
                wav = await self.tts.synthesize(
                    result.text, voice=cfg.capability.voice_name, rate=cfg.capability.voice_rate)
                if wav:
                    await self._safe_send(target, [{
                        "type": "record", "data": {"file": file_to_base64_uri(wav)}}])
                    self.stats.voice_sent += 1
                    self.log("ok", f"已发送语音（{len(result.text)} 字 → {wav.name}）")
                else:
                    self.log("warn", "语音合成不可用，已自动降级为文字")
                    await self._send_text(target, result.text, cfg)
            else:
                await self._send_text(target, result.text, cfg)

            if cfg.capability.sticker_reply and not images and self._should_sticker(text):
                sticker = StickerLibrary(cfg.capability.sticker_dir).pick()
                if sticker:
                    await self._safe_send(target, [{
                        "type": "image", "data": {"file": file_to_base64_uri(sticker)}}])
                    self.log("info", f"顺手发了个表情包：{sticker.name}")
        except Exception as exc:
            self.stats.failed += 1
            self.log("error", f"发送失败：{type(exc).__name__}: {exc}")
            return

        self.stats.replied += 1
        self.stats.total_latency_ms += latency
        self._activity({
            "dir": "out", "who": cfg.persona.nickname, "text": result.text[:80],
            "target": target["type"], "at": time.time(),
            "offline": result.offline, "latency_ms": latency,
        })
        self.log("ok", f"回复完成（{latency}ms，{result.model}）")

    # ------------------------------------------------------------------ #
    def _parse(self, segments: list[dict], self_id: str) -> tuple[str, list[str], bool]:
        texts: list[str] = []
        images: list[str] = []
        at_me = False
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            kind = seg.get("type")
            data = seg.get("data") or {}
            if kind == "text":
                texts.append(str(data.get("text") or ""))
            elif kind == "at":
                if str(data.get("qq")) == self_id:
                    at_me = True
            elif kind == "image":
                url = data.get("url") or data.get("file")
                if url:
                    images.append(str(url))
            elif kind == "record":
                texts.append("[语音]")
            elif kind == "face":
                texts.append("[表情]")
        text = "".join(texts).replace(f"@{self_id}", "").strip()
        return text, images, at_me

    def _history(self, key: str) -> list[dict]:
        return list(self.sessions.get(key, []))

    def _remember(self, key: str, user_text: str, reply: str, turns: int) -> None:
        buf = self.sessions.get(key)
        if buf is None:
            buf = deque(maxlen=max(2, turns * 2))
            self.sessions[key] = buf
        buf.append({"role": "user", "content": user_text[:500]})
        buf.append({"role": "assistant", "content": reply[:800]})

    def _split(self, text: str, limit: int) -> list[str]:
        text = (text or "").strip()
        if not text:
            return []
        if len(text) <= limit:
            return [text]
        chunks, buf = [], ""
        for piece in _SPLIT_RE.split(text):
            if not piece:
                continue
            if len(buf) + len(piece) <= limit:
                buf += piece
            else:
                if buf:
                    chunks.append(buf.strip())
                buf = piece
        if buf.strip():
            chunks.append(buf.strip())
        return chunks[:4] or [text[:limit]]

    async def _send_text(self, target: dict, text: str, cfg) -> None:
        if cfg.capability.split_long:
            bubbles = self._split(text, max(60, cfg.capability.max_bubble_chars))
        else:
            bubbles = [text]
        for i, bubble in enumerate(bubbles):
            if i:
                await asyncio.sleep(0.55)
            await self._safe_send(target, [{"type": "text", "data": {"text": bubble}}])

    async def _safe_send(self, target: dict, message: list[dict]) -> Any:
        if self.client is None:
            raise RuntimeError("协议端未连接")
        if target["type"] == "group":
            return await self.client.send_group(target["id"], message)
        return await self.client.send_private(target["id"], message)

    @staticmethod
    def _roll(percent: int) -> bool:
        return random.randint(1, 100) <= max(0, min(100, percent))

    @staticmethod
    def _should_sticker(text: str) -> bool:
        keys = ("哈哈", "笑死", "嘿嘿", "hhh", "233", "离谱", "无语", "好家伙")
        return any(k in text.lower() for k in keys) and random.random() < 0.6

    def _activity(self, item: dict) -> None:
        self.stats.recent.append(item)
        if self.on_activity:
            try:
                self.on_activity(item)
            except Exception:
                pass
