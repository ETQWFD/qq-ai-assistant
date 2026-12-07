"""消息大脑：事件 → 准入 → 记忆 → 人格化回复 → 语音/图片/视频/表情。"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import store
from ..llm import LLMClient, LLMError
from ..media import StickerLibrary, TTSEngine, file_to_base64_uri, image_to_data_uri
from ..media_lib import ImageGenerator, MediaLibrary, to_base64_uri
from ..creator import image_to_video, make_sticker, mood_of
from ..memory import memory
from .onebot import OneBotClient

HELP_TEXT = (
    "【QQ 助手 · 普通聊天模式】\n"
    "直接跟我说就行，我按设定的人格回你。\n"
    "/重置 清空这段记忆\n"
    "/人格 看看我现在是谁\n"
    "/画 一只橘猫 让我画一张发你\n"
    "/图 来张图 从图库里挑一张\n"
    "/视频 发段视频\n"
    "/帮助 再看一遍"
)

_SPLIT_RE = re.compile(r"(?<=[。！？!?…~\n])")
_IMG_START = re.compile(r"^(帮我|给我|请)?\s*(画|绘制|生成|做一张)")
_IMG_ASK = re.compile(r"(发|来|给我|看看).{0,4}(图|图片|照片|插画|头像)")
_VIDEO_ASK = re.compile(r"(发|来|给我|看看).{0,4}(视频|短片|动图)|^看视频")


def _is_image_intent(text: str) -> bool:
    return bool(_IMG_START.search(text) or _IMG_ASK.search(text))


def _is_video_intent(text: str) -> bool:
    return bool(_VIDEO_ASK.search(text))

_FACT_RULES = [
    (re.compile(r"我(?:的名字)?叫\s*([\u4e00-\u9fa5A-Za-z0-9_]{1,12})"), "叫 {0}"),
    (re.compile(r"叫我\s*([\u4e00-\u9fa5A-Za-z0-9_]{1,12})"), "希望被叫作 {0}"),
    (re.compile(r"我(?:住|来自|老家)\s*(?:在)?\s*([\u4e00-\u9fa5]{2,10})"), "在 {0}"),
    (re.compile(r"我(?:住|在)\s*([\u4e00-\u9fa5]{2,6}?)(?:做|工作|上班|生活|读书|上学|发展)"), "在 {0}"),
    (re.compile(r"我(?:在|是)\s*([\u4e00-\u9fa5A-Za-z0-9]{2,12})\s*(?:上班|工作|读书|上学|念书)"), "在 {0} 上班/上学"),
    (re.compile(r"我(?:喜欢|爱)\s*([\u4e00-\u9fa5A-Za-z0-9，、 ]{1,16})"), "喜欢 {0}"),
    (re.compile(r"我(?:讨厌|不喜欢)\s*([\u4e00-\u9fa5A-Za-z0-9，、 ]{1,16})"), "讨厌 {0}"),
    (re.compile(r"我(?:的)?生日(?:是|在)?\s*([0-9]{1,4}[月./-][0-9]{1,2}日?)"), "生日 {0}"),
]


@dataclass
class Stats:
    received: int = 0
    replied: int = 0
    failed: int = 0
    voice_sent: int = 0
    images_sent: int = 0
    videos_sent: int = 0
    images_seen: int = 0
    total_latency_ms: int = 0
    started_at: float = 0.0
    last_event_at: float = 0.0
    recent: deque = field(default_factory=lambda: deque(maxlen=40))

    def carry(self) -> "Stats":
        """重启机器人时沿用累计计数，概览不会突然归零。"""
        nxt = Stats()
        for field_name in ("received", "replied", "failed", "voice_sent",
                           "images_sent", "videos_sent", "images_seen", "total_latency_ms"):
            setattr(nxt, field_name, getattr(self, field_name))
        nxt.recent = deque(self.recent, maxlen=40)
        return nxt

    def snapshot(self) -> dict:
        avg = int(self.total_latency_ms / self.replied) if self.replied else 0
        return {
            "received": self.received, "replied": self.replied, "failed": self.failed,
            "voice_sent": self.voice_sent, "images_sent": self.images_sent,
            "videos_sent": self.videos_sent, "images_seen": self.images_seen,
            "avg_latency_ms": avg,
            "uptime_sec": int(time.time() - self.started_at) if self.started_at else 0,
            "last_event_at": self.last_event_at,
            "recent": list(self.recent),
        }


class Brain:
    def __init__(self, log, on_activity=None, previous: Stats | None = None) -> None:
        self.log = log
        self.on_activity = on_activity
        self.stats = previous.carry() if previous is not None else Stats()
        self.sessions: dict[str, deque] = {}
        self._seen: OrderedDict[str, float] = OrderedDict()
        self.tts = TTSEngine()
        self.client: OneBotClient | None = None
        self.after_reply = None
        self._hint_at: dict[str, float] = {}

    def attach(self, client: OneBotClient) -> None:
        self.client = client
        self.stats.started_at = time.time()

    def clear_session(self, key: str | None = None) -> int:
        rows = memory.list_sessions(limit=999)
        if key is None:
            for row in rows:
                memory.clear_session(row["id"])
            self.sessions.clear()
            return len(rows)
        for row in rows:
            if row["key"] == key:
                memory.clear_session(row["id"])
        self.sessions.pop(key, None)
        return 1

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

        text, images, at_me, video_seen = self._parse(segments, self_id)
        group_id = str(payload.get("group_id") or "")
        raw_text = text.strip()

        # —— 官方机器人：只跟主人聊，陌生人用配对码绑定 —— #
        if cfg.qq.platform == "official" and cfg.qq.owner_only:
            owner = cfg.qq.owner_id
            if not owner:
                if msg_type == "private" and cfg.qq.pair_code and raw_text == cfg.qq.pair_code:
                    store.update({"qq": {"owner_id": user_id}})
                    self.log("ok", f"主人已绑定：{user_id}")
                    await self._say({"type": "private", "id": user_id},
                                    "绑定好了，以后这里只有你和我。想聊什么都可以，我一直在。")
                    self._activity({"dir": "in", "who": "系统", "text": "主人配对成功",
                                    "target": "private", "at": time.time()})
                else:
                    self.log("info", f"未绑定状态下忽略来自 {user_id} 的消息（需配对码）")
                    now = time.time()
                    if msg_type == "private" and now - self._hint_at.get(user_id, 0) > 600:
                        self._hint_at[user_id] = now
                        await self._say({"type": "private", "id": user_id},
                                        "我还没绑定主人。请打开 127.0.0.1:45348 的「QQ 助手配置」，"
                                        "把那里的 6 位配对码发给我，就能开始聊了。")
                return
            if user_id != owner:
                self.log("info", f"已忽略非主人消息：{user_id}")
                return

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
        if not text and not images and not video_seen:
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
        sid = 0
        if cfg.memory.enabled:
            sid = memory.upsert_session(
                session_key, target_type=target["type"], target_id=str(target["id"]),
                user_id=user_id, nickname=str(sender))
            if cfg.memory.auto_facts and text:
                for fact in self._extract_facts(text):
                    memory.add_fact(sid, fact)

        self.log("info", f"[{msg_type}] {sender}: {text[:40] or ('[图片]' if images else '[视频]')}")
        self._activity({"dir": "in", "who": str(sender),
                        "text": text[:80] or ("[图片]" if images else "[视频]"),
                        "target": target["type"], "at": time.time()})

        # ---------------- 内置指令 ---------------- #
        if text in ("/重置", "重置", "/reset"):
            if sid:
                memory.clear_session(sid)
            self.sessions.pop(session_key, None)
            await self._say(target, "好，刚刚聊的我先忘掉，我们重新开始。")
            return
        if text in ("/人格", "/人格设定"):
            from ..persona import PRESET_MAP
            preset = PRESET_MAP.get(cfg.persona.preset_id, {})
            await self._say(target, f"我现在是「{preset.get('name', '自定义')}」，叫我 {cfg.persona.nickname} 就好。")
            return
        if text in ("/帮助", "/help", "帮助"):
            await self._say(target, HELP_TEXT)
            return
        if text.startswith("/画"):
            await self._send_generated(target, text[2:].strip() or "一张温暖的插画", cfg, sender)
            return
        if text in ("/图", "/图片"):
            await self._send_from_library(target, "image", "", cfg, sender)
            return
        if text in ("/视频",):
            await self._send_from_library(target, "video", "", cfg, sender)
            return

        if not text:
            text = "（对方发来一条图片/视频，没有配文字）"

        # ---------------- 生成回复 ---------------- #
        if cfg.qq.reply_delay_ms:
            await asyncio.sleep(min(max(0, cfg.qq.reply_delay_ms) / 1000, 3.0))

        vision_images: list[str] = []
        if images and cfg.capability.image_understand:
            for url in images[:2]:
                data_uri = await image_to_data_uri(url)
                if data_uri:
                    vision_images.append(data_uri)

        history = self._history(sid, session_key, cfg)
        memory_ctx = self._memory_context(sid) if sid else ""
        llm = LLMClient(cfg.ai, cfg.persona)
        started = time.perf_counter()
        quick = self._quick_answer(text)
        if quick:
            await self._after_reply(target, text, quick, cfg, sid, session_key)
            return
        try:
            result = await llm.chat(text, history=history, images=vision_images,
                                    memory_context=memory_ctx)
        except LLMError as exc:
            self.stats.failed += 1
            self.log("error", f"模型调用失败：{exc}")
            await self._say(target, "我这边模型接口刚刚没接上，稍等一下再跟我说一句好不好？")
            return

        latency = int((time.perf_counter() - started) * 1000)
        if sid:
            memory.add_message(sid, "user", text)
            memory.add_message(sid, "assistant", result.text)

        try:
            if cfg.capability.voice_reply and self._roll(cfg.capability.voice_probability):
                wav = await self.tts.synthesize(result.text, voice=cfg.capability.voice_name,
                                                rate=cfg.capability.voice_rate)
                if wav:
                    await self._safe_send(target, [{"type": "record",
                                                    "data": {"file": file_to_base64_uri(wav)}}])
                    self.stats.voice_sent += 1
                    self.log("ok", f"已发送语音（{len(result.text)} 字）")
                else:
                    self.log("warn", "语音合成不可用，已降级为文字")
                    await self._send_text(target, result.text, cfg)
            else:
                await self._send_text(target, result.text, cfg)

            await self._maybe_media(target, text, cfg, sender)
        except Exception as exc:
            self.stats.failed += 1
            self.log("error", f"发送失败：{type(exc).__name__}: {exc}")
            return

        if cfg.capability.sticker_reply and not images and self._should_sticker(text, cfg):
            sticker = None
            if (cfg.capability.sticker_generate
                    and random.random() < cfg.capability.sticker_generate_probability):
                sticker = await asyncio.to_thread(make_sticker, self._sticker_text(text), mood_of(text))
            if not sticker:
                sticker = StickerLibrary(cfg.capability.sticker_dir).pick()
            if sticker:
                await self._safe_send(target, [{"type": "image", "data": {"file": file_to_base64_uri(sticker)}}])
                self.log("info", f"顺手发了个表情包：{sticker.name}")

        self.stats.replied += 1
        self.stats.total_latency_ms += latency
        self._activity({"dir": "out", "who": cfg.persona.nickname, "text": result.text[:80],
                        "target": target["type"], "at": time.time(),
                        "offline": result.offline, "latency_ms": latency})
        self.log("ok", f"回复完成（{latency}ms，{result.model}）")

        if sid and cfg.memory.enabled and memory.count(sid) >= max(6, cfg.memory.summarize_after):
            asyncio.create_task(self._summarize(sid, cfg))

        # 官方机器人不能主动发消息：把排队的分享带出去
        if getattr(self, "after_reply", None):
            try:
                await self.after_reply(target)
            except Exception:
                pass


    # ------------------------------------------------------------------ #
    # 一些必须答对的小事：时间、能力、笑话、夸人
    # ------------------------------------------------------------------ #
    _JOKES = [
        "同事问我为什么天天带饭，我说省钱。他说省钱干嘛，我说攒钱买个大点的饭盒。",
        "我妈让我把冰箱里的鱼拿出来解冻，我拿出来放桌上了。她说要泡水里，我说它已经在水里了啊——鱼缸里。",
        "老板说公司是家，我信了，于是我把加班费当家用要了。",
        "健身房教练问我目标是什么，我说想瘦。他说那你怎么还来练？我说我练的是意志力。",
        "朋友说他有选择困难症，我说那你选一个吧，他说好，然后选了三个小时。",
        "我跟我家猫讲道理，它听完看了我一眼，把我的水杯推下了桌。我觉得它听懂了。",
        "有人问我为什么不谈恋爱，我说我在等一个不用我解释的人，然后我单身到了现在。",
    ]
    _PRAISE = [
        "你今天能把这一天过完，就已经很厉害了。真的，不是场面话。",
        "你身上有种劲儿，平时看不出来，一到要紧时候就冒头。",
        "你说话挺让人舒服的，不端着，也不敷衍。",
        "别老觉得自己不够好，你已经在很多人做不到的地方坚持着了。",
    ]

    def _quick_answer(self, text: str) -> str:
        from datetime import datetime
        t = (text or "").strip()
        if not t or len(t) > 40:
            return ""
        now = datetime.now()
        week = "一二三四五六日"[now.weekday()]
        if re.search(r"(几号|几月几|今天.{0,4}(日期|星期|周几)|星期几|周几)", t) and not re.search(r"(你|他|她)", t):
            return f"今天 {now.month} 月 {now.day} 日，星期{week}。"
        if re.search(r"(几点|现在.{0,2}(时间|钟)|什么时间)", t):
            return f"现在 {now.hour:02d}:{now.minute:02d}，北京时间。"
        if re.search(r"(你会(什么|干嘛|干啥|做什么)|能干什么|有什么功能|会些什么)", t):
            return ("我会陪你聊天、记着你说过的事，也能发图片、短视频、表情包和语音。"
                    "写代码做表格这类活儿我干不了，只开了聊天模式。")
        if "笑话" in t and re.search(r"(讲|说|来|给我)", t):
            return random.choice(self._JOKES)
        if re.search(r"(夸夸我|夸我|表扬我)", t):
            return random.choice(self._PRAISE)
        return ""

    # ------------------------------------------------------------------ #
    # 媒体
    # ------------------------------------------------------------------ #
    async def _maybe_media(self, target: dict, text: str, cfg, sender: str) -> None:
        lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
        if cfg.media.send_video and _is_video_intent(text):
            path = lib.pick("video")
            if path:
                await self._send_video(target, path)
                return
            # 视频库空了就自己做一个：AI 画一张 → 运镜成 4 秒
            gen = ImageGenerator(cfg.image_gen)
            still = None
            if gen.ready:
                still, err = await gen.generate("一张适合做短视频封面的插画，竖构图")
                if not still:
                    self.log("warn", f"视频素材画图失败：{err}")
            if still is None:
                still = lib.pick("image")
            if still is None:
                # 画图也不可用、图库也空：用表情包引擎现做一张竖版图当封面
                still = await asyncio.to_thread(make_sticker, text[:6] or "看你", mood_of(text), 720)
                self.log("info", "视频封面用自制图片顶上")
            if still:
                clip = await asyncio.to_thread(image_to_video, Path(still))
                if clip:
                    await self._send_video(target, clip)
                    self.log("ok", "视频库为空，已用图片运镜现做一段")
                    return
            self.log("warn", "做不出视频，跳过")
            return
        if not cfg.media.send_image:
            return
        if not _is_image_intent(text):
            return
        gen = ImageGenerator(cfg.image_gen)
        if gen.ready:
            prompt = re.sub(r"^(帮我|给我|请)?\s*(画|生成|做|发|来)\s*(一|个|张|幅|段)?", "", text).strip()
            path, err = await gen.generate(prompt or text)
            if path:
                await self._send_image(target, path)
                self.log("ok", "AI 画好一张图并已发送")
                return
            self.log("warn", f"画图失败，改用图库：{err}")
        path = lib.pick("image")
        if path:
            await self._send_image(target, path)
            return
        # 图库空、画图也没开：现场做一张表情图，保证「要图有图」
        made = await asyncio.to_thread(make_sticker, text[:6] or "给", mood_of(text), 720)
        if made:
            await self._send_image(target, made)
            self.log("ok", "图库为空，已现做一张图发出")
        else:
            self.log("warn", "图片库为空，跳过图片发送")

    async def _send_generated(self, target: dict, prompt: str, cfg, sender: str) -> None:
        gen = ImageGenerator(cfg.image_gen)
        if gen.ready:
            path, err = await gen.generate(prompt)
            if path:
                await self._send_image(target, path)
                self.log("ok", f"按「{prompt[:20]}」画了一张图")
                return
            self.log("warn", f"画图失败：{err}")
        await self._send_from_library(target, "image", prompt, cfg, sender)

    async def _send_from_library(self, target: dict, kind: str, keyword: str, cfg, sender: str) -> None:
        lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
        path = lib.pick(kind, keyword)
        if not path:
            await self._say(target, "我这边还没有素材，先去设置页的媒体库里放几张吧。")
            return
        if kind == "image":
            await self._send_image(target, path)
        else:
            await self._send_video(target, path)

    async def _send_image(self, target: dict, path) -> None:
        await self._safe_send(target, [{"type": "image", "data": {"file": to_base64_uri(path)}}])
        self.stats.images_sent += 1
        self._activity({"dir": "out", "who": "图片", "text": f"[图片] {path.name}",
                        "target": target["type"], "at": time.time()})

    async def _send_video(self, target: dict, path) -> None:
        await self._safe_send(target, [{"type": "video", "data": {"file": to_base64_uri(path)}}])
        self.stats.videos_sent += 1
        self._activity({"dir": "out", "who": "视频", "text": f"[视频] {path.name}",
                        "target": target["type"], "at": time.time()})

    # ------------------------------------------------------------------ #
    # 记忆
    # ------------------------------------------------------------------ #
    def _history(self, sid: int, key: str, cfg) -> list[dict]:
        if sid:
            return memory.history(sid, limit=max(2, cfg.memory.max_context))
        return list(self.sessions.get(key, []))

    def _memory_context(self, sid: int) -> str:
        parts = []
        summary = memory.summary(sid)
        if summary:
            parts.append(f"之前聊过的内容摘要：{summary}")
        facts = memory.facts(sid)
        if facts:
            parts.append("你记得关于 TA 的事：\n" + "\n".join(f"- {f['content']}" for f in facts[-12:]))
        if not parts:
            return ""
        parts.append("自然地用上这些记忆，不要逐条复述，也不要声称记错了。")
        return "\n".join(parts)

    @staticmethod
    def _extract_facts(text: str) -> list[str]:
        facts = []
        for pattern, tpl in _FACT_RULES:
            m = pattern.search(text)
            if m:
                value = m.group(1).strip("，。！？、 ")
                if 1 <= len(value) <= 16:
                    facts.append(tpl.format(value))
        return facts[:3]

    async def _summarize(self, sid: int, cfg) -> None:
        try:
            upto = memory.count(sid)
            if upto - memory.summarized_upto(sid) < max(4, cfg.memory.summarize_after):
                return
            msgs = memory.messages(sid, limit=30)
            if not msgs:
                return
            transcript = "\n".join(
                f"{'TA' if m['role'] == 'user' else '我'}: {m['content'][:120]}" for m in msgs)
            summary = ""
            if cfg.ai.api_key and cfg.ai.model:
                llm = LLMClient(cfg.ai, cfg.persona)
                try:
                    res = await llm.chat(
                        "把下面这段聊天压缩成不超过 100 字的记忆摘要，只保留人物、事件、情绪和约定，"
                        "不要寒暄，不要评价：\n" + transcript)
                    summary = res.text[:200]
                except LLMError:
                    summary = ""
            if not summary:
                users = [m["content"][:30] for m in msgs if m["role"] == "user"][-5:]
                summary = "近期聊到：" + "；".join(users)
            memory.set_summary(sid, summary, upto)
            self.log("info", f"已更新对话摘要（{upto} 条）")
        except Exception as exc:
            self.log("warn", f"生成摘要失败：{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ #
    def _parse(self, segments: list[dict], self_id: str) -> tuple[str, list[str], bool, bool]:
        texts, images = [], []
        at_me = False
        video = False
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
            elif kind == "video":
                video = True
                texts.append("[视频]")
            elif kind == "record":
                texts.append("[语音]")
            elif kind == "face":
                texts.append("[表情]")
        text = "".join(texts).replace(f"@{self_id}", "").strip()
        return text, images, at_me, video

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

    async def _say(self, target: dict, text: str) -> None:
        await self._safe_send(target, [{"type": "text", "data": {"text": text}}])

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
    def _sticker_text(text: str) -> str:
        for key, tpl in (("累", "累瘫了"), ("加班", "又加班"), ("哈哈", "哈哈哈"), ("笑死", "笑死"),
                         ("无语", "无语"), ("离谱", "离谱"), ("好耶", "好耶"), ("谢谢", "谢谢你")):
            if key in text:
                return tpl
        return "在呢"

    @staticmethod
    def _should_sticker(text: str, cfg=None) -> bool:
        keys = ("哈哈", "笑死", "嘿嘿", "hhh", "233", "离谱", "无语", "好家伙")
        chance = getattr(getattr(cfg, "capability", None), "sticker_probability", 0.6)
        return any(k in text.lower() for k in keys) and random.random() < chance

    def _activity(self, item: dict) -> None:
        self.stats.recent.append(item)
        if self.on_activity:
            try:
                self.on_activity(item)
            except Exception:
                pass
