"""本地联调用的假协议端 + 假模型，不依赖真实 QQ / 真实 API。

启动：
    python tests/mock_server.py            # 协议端 :3001  ws，模型 :18080 /v1
接口：
    POST /_send        注入一条 QQ 消息事件
    GET  /_received    取出机器人发出的动作
    POST /_reset       清空
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from aiohttp import web

STATE: dict[str, Any] = {"clients": set(), "received": [], "sent": [], "self_id": 10001}


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024)
    await ws.prepare(request)
    STATE["clients"].add(ws)
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except Exception:
                continue
            action = data.get("action")
            echo = data.get("echo")
            params = data.get("params") or {}
            if action == "get_login_info":
                resp = {"status": "ok", "retcode": 0, "echo": echo,
                        "data": {"user_id": STATE["self_id"], "nickname": "测试号"}}
            elif action in ("send_private_msg", "send_group_msg"):
                STATE["received"].append({"action": action, "params": params,
                                          "at": time.time()})
                resp = {"status": "ok", "retcode": 0, "echo": echo,
                        "data": {"message_id": int(time.time() * 1000)}}
            else:
                resp = {"status": "ok", "retcode": 0, "echo": echo, "data": None}
            await ws.send_str(json.dumps(resp, ensure_ascii=False))
    finally:
        STATE["clients"].discard(ws)
    return ws


async def push(request: web.Request) -> web.Response:
    body = await request.json()
    state = STATE
    body.setdefault("post_type", "message")
    body.setdefault("self_id", state["self_id"])
    body.setdefault("message_id", int(time.time() * 1000))
    body.setdefault("time", int(time.time()))
    state["sent"].append(body)
    dead = []
    for ws in state["clients"]:
        try:
            await ws.send_str(json.dumps(body, ensure_ascii=False))
        except Exception:
            dead.append(ws)
    for ws in dead:
        state["clients"].discard(ws)
    return web.json_response({"ok": True, "delivered": len(state["clients"])})


async def received(request: web.Request) -> web.Response:
    return web.json_response({"items": STATE["received"], "sent": STATE["sent"]})


async def reset(request: web.Request) -> web.Response:
    STATE["received"].clear()
    STATE["sent"].clear()
    return web.json_response({"ok": True})


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "clients": len(STATE["clients"])})


async def completions(request: web.Request) -> web.Response:
    if not request.headers.get("Authorization"):
        return web.json_response({"error": {"message": "missing api key"}}, status=401)
    body = await request.json()
    messages = body.get("messages") or []
    system = next((m["content"] for m in messages if m.get("role") == "system"), "")
    user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    if isinstance(user, list):
        user = "".join(p.get("text", "") for p in user if isinstance(p, dict))
    persona_loaded = "硬性约束" in str(system)
    marker = "（人格已加载）" if persona_loaded else ""
    content = f"我听到你说「{user}」。{marker}先别急着解决什么，跟我说说最堵心的是哪一件？"
    return web.json_response({
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model", "mock-model"),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
    })


def build_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", ws_handler)
    app.router.add_post("/_send", push)
    app.router.add_get("/_received", received)
    app.router.add_post("/_reset", reset)
    app.router.add_get("/_health", health)
    app.router.add_post("/v1/chat/completions", completions)
    return app


async def main() -> None:
    app = build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 3001).start()
    await web.TCPSite(runner, "127.0.0.1", 18080).start()
    print("mock 协议端 ws://127.0.0.1:3001  假模型 http://127.0.0.1:18080/v1")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
