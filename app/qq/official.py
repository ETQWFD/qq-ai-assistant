"""QQ 开放平台官方机器人（QQ Bot API v2）客户端。

与 OneBot 客户端对上层暴露同样的接口（send_private / send_group / state），
所以 Brain 不需要区分平台。

协议要点（均来自官方公开文档）：
- 取 token：POST {token_url}  {"appId","clientSecret"} → {"access_token","expires_in"}
- 调用 API：Authorization: QQBot {access_token}，X-Union-Appid: {app_id}
- 事件：GET /gateway 拿 wss 地址，op2 identify（token 前缀 QQBot），op1 心跳
- 被动回复：/v2/users/{openid}/messages 或 /v2/groups/{group_openid}/messages
- 富媒体：先 /files 上传拿 file_info，再 msg_type=7 发 media
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
import websockets

from .onebot import BotState

EventHandler = Callable[[dict], Awaitable[None]]
LogHandler = Callable[[str, str], None]

# 公开消息事件（C2C 私聊 + 群 @）都在这个 intent 里
INTENT_PUBLIC_MESSAGES = 1 << 25


@dataclass
class OfficialBot:
    app_id: str
    app_secret: str
    api_base: str = "https://api.sgroup.qq.com"
    token_url: str = "https://bots.qq.com/app/getAppAccessToken"
    sandbox: bool = False
    intents: int = INTENT_PUBLIC_MESSAGES
    on_event: EventHandler | None = None
    on_log: LogHandler | None = None
    state: BotState = field(default_factory=BotState)

    _task: asyncio.Task | None = None
    _closing: bool = False
    _token: str = ""
    _token_exp: float = 0.0
    _seq: int | None = None
    _last_msg_id: dict[str, str] = field(default_factory=dict)
    _msg_seq: dict[str, int] = field(default_factory=dict)
    _self_name: str = "机器人"
    _last_close: str = ""

    # ------------------------------------------------------------------ #
    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            self.on_log(level, msg)

    @property
    def _base(self) -> str:
        base = (self.api_base or "https://api.sgroup.qq.com").rstrip("/")
        if self.sandbox and "sandbox" not in base:
            base = base.replace("https://api.sgroup.qq.com", "https://sandbox.api.sgroup.qq.com")
        return base

    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._closing = False
        self.state.status = "connecting"
        self._task = asyncio.create_task(self._run(), name="official-bot")

    async def stop(self) -> None:
        self._closing = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        self.state.status = "stopped"

    # ------------------------------------------------------------------ #
    # token / 网关
    # ------------------------------------------------------------------ #
    async def fetch_token(self) -> tuple[str, int]:
        async with httpx.AsyncClient(timeout=20) as cli:
            resp = await cli.post(self.token_url,
                                  json={"appId": str(self.app_id), "clientSecret": self.app_secret})
            data = resp.json() if resp.content else {}
        if resp.status_code >= 400 or not data.get("access_token"):
            raise RuntimeError(f"取 token 失败 {resp.status_code}: {str(data)[:160]}")
        self._token = str(data["access_token"])
        ttl = int(data.get("expires_in") or 7200)
        self._token_exp = time.time() + ttl
        return self._token, ttl

    async def _ensure_token(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        await self.fetch_token()
        return self._token

    async def _gateway(self) -> str:
        token = await self._ensure_token()
        async with httpx.AsyncClient(timeout=20) as cli:
            resp = await cli.get(f"{self._base}/gateway", headers=self._headers(token))
            data = resp.json()
        if not data.get("url"):
            raise RuntimeError(f"获取网关失败：{str(data)[:160]}")
        return str(data["url"])

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"QQBot {token}",
            "X-Union-Appid": str(self.app_id),
            "Content-Type": "application/json",
        }

    # ------------------------------------------------------------------ #
    async def _run(self) -> None:
        backoff = 3
        while not self._closing:
            try:
                self.state.status = "connecting"
                token, _ = await self.fetch_token()
                url = await self._gateway()
                self._log("info", f"官方机器人：正在连接网关 {url}")
                async with websockets.connect(url, max_size=16 * 1024 * 1024,
                                              ping_interval=20, ping_timeout=20,
                                              close_timeout=5) as ws:
                    await self._session(ws, token)
                if not self._closing:
                    self.state.status = "connecting"
                backoff = 3
            except asyncio.CancelledError:
                break
            except Exception as exc:
                # 交给本协程自己重连，别把状态打成 error 让看门狗再开一个实例
                self.state.status = "connecting"
                self.state.last_error = f"{type(exc).__name__}: {exc}"[:200]
                self.state.reconnects += 1
                self._log("warn", f"官方机器人连接异常：{self.state.last_error}，{backoff}s 后重试")
            if self._closing:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)

    async def _session(self, ws, token: str) -> None:
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
        interval = (hello.get("d") or {}).get("heartbeat_interval", 41250) / 1000
        interval = max(10.0, min(interval, 30.0))   # 网关偶尔不推 hello 间隔，别等太久被判定掉线
        await ws.send(json.dumps({
            "op": 2,
            "d": {"token": f"QQBot {token}", "intents": self.intents,
                  "shard": [0, 1], "properties": {}},
        }, ensure_ascii=False))
        self.state.connected_at = time.time()
        worker = asyncio.create_task(self._heartbeat(ws, interval))
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                await self._dispatch(ws, msg)
        finally:
            worker.cancel()
            code = getattr(ws, "close_code", None)
            reason = getattr(ws, "close_reason", "") or ""
            if code:
                self._last_close = f"{code} {reason}".strip()
                self._log("warn", f"网关断开：close={self._last_close}")
            self.state.status = "stopped" if self._closing else "connecting"

    async def _heartbeat(self, ws, interval: float) -> None:
        try:
            while True:
                await asyncio.sleep(interval)
                await ws.send(json.dumps({"op": 1, "d": self._seq}))
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def _dispatch(self, ws, msg: dict) -> None:
        op = msg.get("op")
        if op == 0:
            self._seq = msg.get("s") or self._seq
            t = msg.get("t")
            d = msg.get("d") or {}
            if t == "READY":
                user = d.get("user") or {}
                self.state.self_id = str(user.get("id") or self.app_id)
                self.state.nickname = str(user.get("username") or "机器人")
                self._self_name = self.state.nickname
                self.state.status = "online"
                self._log("ok", f"官方机器人已上线：{self.state.nickname}")
                return
            if t in ("C2C_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE"):
                self.state.events_received += 1
                payload = self._normalize(t, d)
                if payload and self.on_event:
                    asyncio.create_task(self.on_event(payload))
            return
        if op == 7:  # 要求重连
            raise RuntimeError("服务端要求重连")
        if op == 9:  # invalid session
            self._token = ""
            raise RuntimeError("会话失效，重新握手")
        if op in (10, 11):
            return

    def _normalize(self, t: str, d: dict) -> dict | None:
        author = d.get("author") or {}
        msg_id = str(d.get("id") or "")
        if not msg_id:
            return None
        content = str(d.get("content") or "").strip()
        segments: list[dict] = []
        if content:
            segments.append({"type": "text", "data": {"text": content}})
        for att in d.get("attachments") or []:
            url = att.get("url") or ""
            ctype = str(att.get("content_type") or "")
            if not url:
                continue
            if ctype.startswith("image"):
                segments.append({"type": "image", "data": {"url": url}})
            elif ctype.startswith("video"):
                segments.append({"type": "video", "data": {"url": url}})
        if t == "GROUP_AT_MESSAGE_CREATE":
            group = str(d.get("group_openid") or "")
            user = str(author.get("member_openid") or "")
            if not group or not user:
                return None
            self._remember_target(f"group:{group}", msg_id)
            return {
                "post_type": "message", "message_type": "group",
                "group_id": group, "user_id": user, "message_id": msg_id,
                "self_id": self.state.self_id, "raw_content": content,
                "sender": {"nickname": author.get("nickname") or user},
                "message": [{"type": "at", "data": {"qq": self.state.self_id}}] + segments,
                "_platform": "official", "_msg_id": msg_id,
            }
        user = str(author.get("user_openid") or author.get("id") or "")
        if not user:
            return None
        self._remember_target(f"user:{user}", msg_id)
        return {
            "post_type": "message", "message_type": "private",
            "user_id": user, "message_id": msg_id,
            "self_id": self.state.self_id, "raw_content": content,
            "sender": {"nickname": author.get("username") or user},
            "message": segments, "_platform": "official", "_msg_id": msg_id,
        }

    def _remember_target(self, key: str, msg_id: str) -> None:
        self._last_msg_id[key] = msg_id
        self._msg_seq[key] = 0

    # ------------------------------------------------------------------ #
    # 发送
    # ------------------------------------------------------------------ #
    async def send_private(self, openid: str, message: list[dict]) -> Any:
        return await self._send("user", str(openid), message)

    async def send_group(self, group_openid: str, message: list[dict]) -> Any:
        return await self._send("group", str(group_openid), message)

    async def _send(self, kind: str, target: str, message: list[dict]) -> Any:
        if not target:
            raise RuntimeError("缺少 openid")
        token = await self._ensure_token()
        key = f"user:{target}" if kind == "user" else f"group:{target}"
        result = None
        for seg in message:
            stype = seg.get("type")
            data = seg.get("data") or {}
            if stype == "text":
                text = str(data.get("text") or "").strip()
                if text:
                    result = await self._post_message(kind, target, token, key,
                                                      content=text, msg_type=0)
            elif stype in ("image", "video", "record"):
                path_or_uri = str(data.get("file") or data.get("url") or "")
                payload, name = _decode_media(path_or_uri, stype)
                if not payload:
                    continue
                file_info = await self._upload(kind, target, token, stype, payload, name)
                if file_info:
                    result = await self._post_message(
                        kind, target, token, key, content=" ",
                        msg_type=7, media={"file_info": file_info})
                else:
                    self._log("warn", "媒体上传失败，已跳过这一段")
        return result

    async def _upload(self, kind: str, target: str, token: str, stype: str,
                      raw: bytes, name: str) -> str:
        file_type = {"image": 1, "video": 2, "record": 3}.get(stype, 4)
        url = f"{self._base}/v2/{'users' if kind == 'user' else 'groups'}/{target}/files"
        body = {
            "file_type": file_type,
            "file_data": base64.b64encode(raw).decode("ascii"),
            "file_name": name,
            "srv_send_msg": False,
        }
        async with httpx.AsyncClient(timeout=120) as cli:
            resp = await cli.post(url, headers=self._headers(token), json=body)
            data = resp.json() if resp.content else {}
        if resp.status_code >= 400:
            raise RuntimeError(f"富媒体上传失败 {resp.status_code}: {str(data)[:160]}")
        info = data.get("file_info") or data.get("file_uuid") or ""
        return str(info)

    async def _post_message(self, kind: str, target: str, token: str, key: str,
                            *, content: str, msg_type: int,
                            media: dict | None = None) -> dict:
        url = f"{self._base}/v2/{'users' if kind == 'user' else 'groups'}/{target}/messages"
        self._msg_seq[key] = self._msg_seq.get(key, 0) + 1
        body: dict[str, Any] = {
            "content": content,
            "msg_type": msg_type,
            "msg_seq": self._msg_seq[key],
        }
        if media:
            body["media"] = media
        msg_id = self._last_msg_id.get(key)
        if msg_id:
            body["msg_id"] = msg_id
        async with httpx.AsyncClient(timeout=40) as cli:
            resp = await cli.post(url, headers=self._headers(token), json=body)
            data = resp.json() if resp.content else {}
        if resp.status_code >= 400:
            raise RuntimeError(f"发送失败 {resp.status_code}: {str(data)[:160]}")
        self.state.actions_sent += 1
        return data


def _decode_media(uri: str, stype: str) -> tuple[bytes, str]:
    """把 base64:// / data: / 本地路径统一读成 bytes。"""
    if not uri:
        return b"", ""
    try:
        if uri.startswith("base64://"):
            return base64.b64decode(uri[9:]), f"media.{_ext(stype)}"
        if uri.startswith("data:") and "," in uri:
            head, b64 = uri.split(",", 1)
            ext = head.split("/")[1].split(";")[0] if "/" in head else _ext(stype)
            return base64.b64decode(b64), f"media.{ext}"
        if uri.startswith(("http://", "https://")):
            with httpx.Client(timeout=60, follow_redirects=True) as cli:
                resp = cli.get(uri)
                if resp.status_code < 400:
                    return resp.content, f"media.{_ext(stype)}"
            return b"", ""
        from pathlib import Path
        path = Path(uri)
        if path.exists():
            return path.read_bytes(), path.name
    except Exception:
        return b"", ""
    return b"", ""


def _ext(stype: str) -> str:
    return {"image": "png", "video": "mp4", "record": "wav"}.get(stype, "bin")


async def probe_official(app_id: str, app_secret: str, *, api_base: str = "https://api.sgroup.qq.com",
                         token_url: str = "https://bots.qq.com/app/getAppAccessToken",
                         sandbox: bool = False, timeout: float = 20) -> dict:
    """设置页「测试官方机器人」：能取到 token 并拿到自身信息即视为通过。"""
    if not app_id or not app_secret:
        return {"ok": False, "message": "请填写 AppID 与 AppSecret"}
    bot = OfficialBot(app_id=app_id, app_secret=app_secret, api_base=api_base,
                      token_url=token_url, sandbox=sandbox)
    try:
        token, ttl = await bot.fetch_token()
    except Exception as exc:
        return {"ok": False, "message": f"取 token 失败：{exc}"[:180]}
    try:
        async with httpx.AsyncClient(timeout=timeout) as cli:
            resp = await cli.get(f"{bot._base}/users/@me", headers=bot._headers(token))
            data = resp.json() if resp.content else {}
        if resp.status_code >= 400:
            return {"ok": True, "message": f"token 有效（{ttl}s），但读取机器人信息失败 {resp.status_code}",
                    "app_id": app_id, "token_ttl": ttl}
        return {"ok": True, "message": "官方机器人凭据有效",
                "nickname": data.get("username") or "", "self_id": str(data.get("id") or ""),
                "token_ttl": ttl}
    except Exception as exc:
        return {"ok": True, "message": f"token 有效（{ttl}s），查询资料超时：{type(exc).__name__}",
                "app_id": app_id, "token_ttl": ttl}
