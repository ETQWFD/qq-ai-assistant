"""OneBot v11 客户端：正向 WebSocket 收事件，WebSocket/HTTP 双通道发动作。

协议端推荐 NapCat（QQ 官方客户端外挂，支持扫码登录）或 Lagrange。
本模块只依赖公开的 OneBot v11 规范，不涉及任何 QQ 私有协议实现。
"""
from __future__ import annotations

import asyncio
import itertools
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
import websockets

EventHandler = Callable[[dict], Awaitable[None]]
LogHandler = Callable[[str, str], None]


@dataclass
class BotState:
    status: str = "stopped"  # stopped | connecting | online | error
    self_id: str = ""
    nickname: str = ""
    last_error: str = ""
    connected_at: float = 0.0
    reconnects: int = 0
    actions_sent: int = 0
    events_received: int = 0


@dataclass
class OneBotClient:
    ws_url: str
    http_url: str
    access_token: str = ""
    on_event: EventHandler | None = None
    on_log: LogHandler | None = None
    state: BotState = field(default_factory=BotState)

    _ws: Any = None
    _task: asyncio.Task | None = None
    _pending: dict[str, asyncio.Future] = field(default_factory=dict)
    _echo: Any = field(default_factory=lambda: itertools.count(1))
    _closing: bool = False
    _workers: set = field(default_factory=set)

    # ------------------------------------------------------------------ #
    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            self.on_log(level, msg)

    def _url(self) -> str:
        if not self.access_token:
            return self.ws_url
        sep = "&" if "?" in self.ws_url else "?"
        return f"{self.ws_url}{sep}access_token={self.access_token}"

    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._closing = False
        self.state.status = "connecting"
        self._task = asyncio.create_task(self._run(), name="onebot-client")

    async def stop(self) -> None:
        self._closing = True
        for task in list(self._workers):
            task.cancel()
        self._workers.clear()
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        self._pending.clear()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        self.state.status = "stopped"

    async def _run(self) -> None:
        backoff = 1.0
        while not self._closing:
            self.state.status = "connecting"
            try:
                self._log("info", f"正在连接协议端 {self.ws_url}")
                async with websockets.connect(self._url(), ping_interval=20,
                                              ping_timeout=20, max_size=16 * 1024 * 1024) as ws:
                    self._ws = ws
                    self.state.status = "online"
                    self.state.connected_at = time.time()
                    self.state.last_error = ""
                    backoff = 1.0
                    self._log("ok", "协议端已连接，QQ 消息通道就绪")
                    # 注意：bootstrap 与事件处理都必须异步派生，
                    # 否则会阻塞下面的 recv 循环，导致动作响应超时。
                    asyncio.create_task(self._bootstrap())
                    async for raw in ws:
                        task = asyncio.create_task(self._dispatch(raw))
                        self._workers.add(task)
                        task.add_done_callback(self._workers.discard)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.state.status = "error"
                self.state.last_error = f"{type(exc).__name__}: {exc}"
                self._log("error", f"连接断开：{self.state.last_error}")
            finally:
                self._ws = None
            if self._closing:
                break
            self.state.reconnects += 1
            wait = min(backoff, 15.0)
            self._log("warn", f"{wait:.0f} 秒后重连（第 {self.state.reconnects} 次）")
            await asyncio.sleep(wait)
            backoff *= 1.7

    async def _bootstrap(self) -> None:
        try:
            info = await self.call("get_login_info")
            if isinstance(info, dict):
                self.state.self_id = str(info.get("user_id") or "")
                self.state.nickname = str(info.get("nickname") or "")
                self._log("ok", f"已登录：{self.state.nickname}（{self.state.self_id}）")
        except Exception as exc:
            self._log("warn", f"获取登录信息失败：{exc}")

    async def _dispatch(self, raw: Any) -> None:
        try:
            payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        echo = payload.get("echo")
        if echo is not None and str(echo) in self._pending:
            fut = self._pending.pop(str(echo))
            if not fut.done():
                fut.set_result(payload)
            return
        self.state.events_received += 1
        if payload.get("post_type") in ("meta_event", "notice"):
            if payload.get("meta_event_type") == "heartbeat":
                return
        if self.on_event:
            try:
                await self.on_event(payload)
            except Exception as exc:
                self._log("error", f"事件处理异常：{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ #
    async def call(self, action: str, params: dict | None = None,
                   timeout: float = 15.0) -> Any:
        params = params or {}
        if self._ws is not None:
            echo = str(next(self._echo))
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self._pending[echo] = fut
            await self._ws.send(json.dumps(
                {"action": action, "params": params, "echo": echo}, ensure_ascii=False))
            self.state.actions_sent += 1
            try:
                resp = await asyncio.wait_for(fut, timeout=timeout)
            finally:
                self._pending.pop(echo, None)
        else:
            url = self.http_url.rstrip("/") + "/" + action
            headers = {"Authorization": f"Bearer {self.access_token}"} if self.access_token else {}
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, json=params, headers=headers)
            resp.raise_for_status()
            self.state.actions_sent += 1
            resp = resp.json()

        if resp.get("status") == "failed" or (resp.get("retcode") not in (0, None)):
            raise RuntimeError(f"OneBot 动作 {action} 失败：{resp.get('wording') or resp.get('message') or resp.get('retcode')}")
        return resp.get("data")

    # ------------------------------------------------------------------ #
    async def send_private(self, user_id: str | int, message: list[dict]) -> Any:
        return await self.call("send_private_msg",
                               {"user_id": int(user_id), "message": message})

    async def send_group(self, group_id: str | int, message: list[dict]) -> Any:
        return await self.call("send_group_msg",
                               {"group_id": int(group_id), "message": message})

    async def send_text(self, target: dict, text: str) -> Any:
        msg = [{"type": "text", "data": {"text": text}}]
        if target["type"] == "group":
            return await self.send_group(target["id"], msg)
        return await self.send_private(target["id"], msg)


# ---------------------------------------------------------------------- #
# 连接预检：给设置页的「测试连接」用
# ---------------------------------------------------------------------- #
async def probe(ws_url: str, access_token: str = "", timeout: float = 5.0) -> dict:
    if not ws_url.startswith(("ws://", "wss://")):
        return {"ok": False, "message": "地址需以 ws:// 或 wss:// 开头"}
    url = ws_url
    if access_token:
        url += ("&" if "?" in url else "?") + f"access_token={access_token}"
    try:
        async with websockets.connect(url, open_timeout=timeout, close_timeout=2) as ws:
            info: dict = {}
            try:
                await ws.send(json.dumps({"action": "get_login_info", "params": {}, "echo": "probe"}))
                raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                payload = json.loads(raw)
                info = payload.get("data") or {}
            except Exception:
                pass
            return {
                "ok": True,
                "message": "协议端已连通",
                "self_id": str(info.get("user_id") or ""),
                "nickname": str(info.get("nickname") or ""),
            }
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"[:180]}
