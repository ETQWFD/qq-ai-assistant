"""主动找你：定时分享刷到的好东西，或者隔太久没说话就来一句。

设计上不依赖任何第三方推荐接口：
- 分享源是本地「分享库」（data/share.json），可以手动加，也可以由外部脚本/Agent 推进来；
- 库里没有东西时，用自带能力现场生成：AI 画图 → 可选运镜成视频 → 表情包兜底；
- 官方机器人不允许主动消息，这时先排队，等用户下次说话后跟着回复一起发出去。
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SHARE_FILE = ROOT / "data" / "share.json"

OPENERS = [
    "刚刷到个东西，觉得你会喜欢。",
    "在忙吗？看到这个想到你了。",
    "给你留了个小东西，闲着看看。",
    "路过看到这个，顺手存下来了。",
    "突然想起你，发你个东西。",
]
PINGS = [
    "在忙吗？我这边一切正常，就是有点安静。",
    "今天怎么样？有空说两句吗。",
    "刚刚想起你，问一句，吃饭了没。",
]


def _load() -> dict:
    if SHARE_FILE.exists():
        try:
            return json.loads(SHARE_FILE.read_text("utf-8"))
        except Exception:
            pass
    return {"items": [], "meta": {"date": "", "count": 0, "last_at": 0, "next_at": 0}}


def _save(data: dict) -> None:
    SHARE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SHARE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(SHARE_FILE)


class ShareStore:
    """分享库：视频/图片/文字链接，带已发标记。"""

    def items(self) -> list[dict]:
        return _load()["items"]

    def add(self, kind: str, *, title: str = "", url: str = "", path: str = "",
            note: str = "") -> dict:
        data = _load()
        item = {"id": f"s{int(time.time() * 1000) % 10 ** 10}{random.randint(10, 99)}",
                "kind": kind if kind in ("video", "image", "text") else "text",
                "title": title.strip(), "url": url.strip(), "path": path.strip(),
                "note": note.strip(), "added_at": time.time(), "sent_at": 0}
        data["items"].append(item)
        _save(data)
        return item

    def delete(self, item_id: str) -> bool:
        data = _load()
        before = len(data["items"])
        data["items"] = [x for x in data["items"] if x["id"] != item_id]
        _save(data)
        return len(data["items"]) < before

    def pick(self, allow_video: bool, allow_image: bool) -> dict | None:
        data = _load()
        pool = [x for x in data["items"] if not x.get("sent_at")
                and ((x["kind"] == "video" and allow_video)
                     or (x["kind"] == "image" and allow_image)
                     or x["kind"] == "text")]
        return random.choice(pool) if pool else None

    def mark_sent(self, item_id: str) -> None:
        data = _load()
        for x in data["items"]:
            if x["id"] == item_id:
                x["sent_at"] = time.time()
        data["meta"]["last_at"] = time.time()
        _save(data)

    def bump_day(self) -> int:
        data = _load()
        today = datetime.now().strftime("%Y-%m-%d")
        if data["meta"].get("date") != today:
            data["meta"]["date"] = today
            data["meta"]["count"] = 0
        data["meta"]["count"] = int(data["meta"].get("count", 0)) + 1
        data["meta"]["last_at"] = time.time()
        _save(data)
        return data["meta"]["count"]

    def today_count(self) -> int:
        data = _load()
        return int(data["meta"].get("count", 0)) if data["meta"].get("date") == datetime.now().strftime("%Y-%m-%d") else 0

    def meta(self) -> dict:
        data = _load()
        return data["meta"]


class ProactiveEngine:
    def __init__(self, supervisor, log) -> None:
        self.sup = supervisor
        self.log = log
        self.store = ShareStore()
        self._task: asyncio.Task | None = None
        self._pending: list[dict] = []
        self.sent: list[dict] = []
        self._last_fire = 0.0
        self._next_at = 0.0

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="proactive")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        from .config import store
        while True:
            try:
                cfg = store.load()
                p = cfg.proactive
                if p.enabled and self.sup.running:
                    now = time.time()
                    if not self._next_at:
                        self._next_at = now + p.interval_min * 60
                    if now >= self._next_at and self._allowed_now(cfg):
                        await self.fire("定时分享")
                        gap = max(10, p.interval_min) * 60
                        self._next_at = time.time() + gap * random.uniform(0.8, 1.25)
                    elif now >= self._next_at:
                        self._next_at = time.time() + 15 * 60
            except Exception as exc:
                self.log("warn", f"主动分享调度异常：{type(exc).__name__}: {exc}")
            await asyncio.sleep(30)

    def _allowed_now(self, cfg) -> bool:
        p = cfg.proactive
        if self.store.today_count() >= max(1, p.daily_max):
            return False
        if len(self._pending) >= 3:      # 官方机器人发不出去时别一直堆
            return False
        if self._in_quiet(p.quiet_start, p.quiet_end):
            return False
        return True

    @staticmethod
    def _in_quiet(start: str, end: str) -> bool:
        try:
            sh, sm = [int(x) for x in start.split(":")]
            eh, em = [int(x) for x in end.split(":")]
        except Exception:
            return False
        now = datetime.now()
        cur = now.hour * 60 + now.minute
        a, b = sh * 60 + sm, eh * 60 + em
        if a == b:
            return False
        return a <= cur < b if a < b else (cur >= a or cur < b)

    # ------------------------------------------------------------------ #
    def _target(self, cfg) -> tuple[str, str] | None:
        t = (cfg.proactive.target or "").strip()
        if t:
            return ("private", t)
        if cfg.qq.platform == "official" and cfg.qq.owner_id:
            return ("private", cfg.qq.owner_id)
        if cfg.qq.whitelist:
            return ("private", str(cfg.qq.whitelist[0]).strip())
        return None

    async def fire(self, reason: str = "手动", *, prefer: str = "") -> dict:
        from .config import store
        from .media_lib import ImageGenerator, MediaLibrary
        from .creator import image_to_video, make_sticker, random_prompt, mood_of

        cfg = store.load()
        if not self.sup.running or not self.sup.client:
            return {"ok": False, "message": "机器人不在线"}
        target = self._target(cfg)
        if not target:
            return {"ok": False, "message": "还没设置分享对象（填 proactive.target 或先绑定主人）"}

        opening = random.choice(OPENERS)
        item = self.store.pick(cfg.proactive.share_videos, cfg.proactive.share_images)
        media_path: Path | None = None
        text = opening

        if item:
            if item.get("title"):
                text += f"\n《{item['title']}》"
            if item.get("note"):
                text += f"\n{item['note']}"
            if item.get("url"):
                text += f"\n{item['url']}"
            if item.get("path") and Path(item["path"]).exists():
                media_path = Path(item["path"])
            kind = item["kind"]
            self.store.mark_sent(item["id"])
        else:
            kind = "text"
            idle_ping = False
            if cfg.proactive.idle_ping_hours and self.sup.brain:
                last = self.sup.brain.stats.last_event_at or 0
                idle_ping = last and (time.time() - last) > cfg.proactive.idle_ping_hours * 3600
            if idle_ping:
                text = random.choice(PINGS)
            elif cfg.proactive.generate_when_empty:
                gen = ImageGenerator(cfg.image_gen)
                if gen.ready:
                    prompt = random_prompt()
                    path, err = await gen.generate(prompt)
                    if path:
                        media_path = Path(path)
                        kind = "image"
                        text = opening + f"\n刚画了一张：{prompt}。"
                        if cfg.proactive.share_videos and random.random() < 0.35:
                            clip = await asyncio.to_thread(image_to_video, Path(path))
                            if clip:
                                media_path, kind = clip, "video"
                                text = opening + "\n画好之后又让它动起来了，看看。"
                    else:
                        self.log("warn", f"主动分享画图失败：{err}")
                if media_path is None:
                    lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
                    path = lib.pick("image") if cfg.proactive.share_images else None
                    if path:
                        media_path, kind = Path(path), "image"
                        text = opening
                if media_path is None and cfg.capability.sticker_generate:
                    sticker = await asyncio.to_thread(make_sticker, "在呢", mood_of(opening))
                    if sticker:
                        media_path, kind = sticker, "image"
                        text = random.choice(PINGS)
            else:
                text = random.choice(PINGS)

        payload = {"type": "text", "data": {"text": text}}
        message = [payload]
        if media_path and kind == "video" and media_path.suffix.lower() in (".mp4", ".mov"):
            message.append({"type": "video", "data": {"file": str(media_path)}})
        elif media_path:
            message.append({"type": "image", "data": {"file": str(media_path)}})

        try:
            if target[0] == "private":
                await self.sup.client.send_private(target[1], message)
            else:
                await self.sup.client.send_group(target[1], message)
            self.store.bump_day()
            entry = {"at": time.time(), "text": text[:120], "kind": kind,
                     "reason": reason, "target": target[1], "media": str(media_path or "")}
            self.sent.append(entry)
            self.sent = self.sent[-50:]
            self.log("ok", f"主动分享已发出（{reason}）：{text[:30]}")
            return {"ok": True, "item": item, "sent": entry}
        except Exception as exc:
            self._pending.append({"type": "text", "data": {"text": text}})
            if media_path:
                seg = "video" if kind == "video" else "image"
                self._pending.append({"type": seg, "data": {"file": str(media_path)}})
            self.log("warn", f"主动消息发送失败，已排队等下次对话：{type(exc).__name__}: {exc}")
            return {"ok": False, "message": f"发送失败，已排队：{exc}"}

    async def flush_pending(self, target: dict) -> int:
        """官方机器人只能被动回复：用户下次说话时把排队的内容带出去。"""
        if not self._pending or not self.sup.running or not self.sup.client:
            return 0
        batch, self._pending = self._pending, []
        try:
            if target.get("type") == "group":
                await self.sup.client.send_group(str(target["id"]), batch)
            else:
                await self.sup.client.send_private(str(target["id"]), batch)
            self.log("info", "已把排队的主动消息带出去")
            return len(batch)
        except Exception as exc:
            self._pending = batch + self._pending
            self.log("warn", f"补发排队的主动消息失败：{exc}")
            return 0

    def status(self) -> dict:
        from .config import store
        cfg = store.load()
        return {
            "enabled": cfg.proactive.enabled,
            "interval_min": cfg.proactive.interval_min,
            "daily_max": cfg.proactive.daily_max,
            "today": self.store.today_count(),
            "next_at": self._next_at,
            "pending": len(self._pending),
            "queue": len([x for x in self.store.items() if not x.get("sent_at")]),
            "sent": self.sent[-10:],
            "target": self._target(cfg)[1] if self._target(cfg) else "",
        }
