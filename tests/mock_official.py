"""假 QQ 开放平台（QQ Bot API v2），用于本地端到端测试，不连接腾讯任何服务。

启动：python tests/mock_official.py     # HTTP+WS 127.0.0.1:18081
接口：
    POST /app/getAppAccessToken     取 token
    GET  /gateway                   返回 wss 地址
    GET  /users/@me                 机器人自身信息
    POST /v2/users/{openid}/files   富媒体上传
    POST /v2/users/{openid}/messages 发消息
    POST /_push                     注入一条 C2C 消息事件
    GET  /_received                 查看机器人发出的内容
    POST /_reset                    清空
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from aiohttp import web

STATE: dict[str, Any] = {"ws": None, "messages": [], "files": [], "seq": 0,
                         "events": 0, "token_calls": 0, "self_id": "100000001",
                         "nickname": "测试官方机器人"}


async def token(request: web.Request) -> web.Response:
    body = await request.json()
    if not body.get("appId") or not body.get("clientSecret"):
        return web.json_response({"code": 400, "message": "missing appId/clientSecret"}, status=400)
    STATE["token_calls"] += 1
    return web.json_response({"access_token": "test-access-token", "expires_in": 7200})


async def gateway(request: web.Request) -> web.Response:
    port = os.getenv("MOCK_OFFICIAL_PORT", "18081")
    return web.json_response({"url": f"ws://127.0.0.1:{port}/ws"})


async def me(request: web.Request) -> web.Response:
    return web.json_response({"id": STATE["self_id"], "username": STATE["nickname"]})


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024)
    await ws.prepare(request)
    STATE["ws"] = ws
    await ws.send_str(json.dumps({"op": 10, "d": {"heartbeat_interval": 30000}}))
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            op = data.get("op")
            if op == 2:
                token_str = (data.get("d") or {}).get("token", "")
                if not token_str.startswith("QQBot "):
                    await ws.close(code=4004, message=b"bad token")
                    return ws
                STATE["seq"] += 1
                await ws.send_str(json.dumps({
                    "op": 0, "s": STATE["seq"], "t": "READY",
                    "d": {"user": {"id": STATE["self_id"], "username": STATE["nickname"]}},
                }))
            elif op == 1:
                await ws.send_str(json.dumps({"op": 11}))
            elif op == 6:
                await ws.send_str(json.dumps({"op": 0, "t": "RESUMED", "s": STATE["seq"], "d": {}}))
    finally:
        STATE["ws"] = None
    return ws


async def push(request: web.Request) -> web.Response:
    body = await request.json()
    ws = STATE["ws"]
    if ws is None:
        return web.json_response({"ok": False, "message": "机器人还没连上"}, status=409)
    STATE["events"] += 1
    STATE["seq"] += 1
    msg_id = body.get("id") or f"MSG{int(time.time() * 1000)}"
    d = {
        "id": msg_id,
        "content": body.get("content", ""),
        "timestamp": int(time.time()),
        "author": {
            "user_openid": body.get("user_openid") or "OWNER_OPENID",
            "username": body.get("username") or "阿澈",
        },
    }
    if body.get("attachments"):
        d["attachments"] = body["attachments"]
    await ws.send_str(json.dumps({"op": 0, "s": STATE["seq"], "t": "C2C_MESSAGE_CREATE", "d": d}))
    return web.json_response({"ok": True, "id": msg_id})


async def upload(request: web.Request) -> web.Response:
    body = await request.json()
    STATE["files"].append({"openid": request.match_info["openid"], "body": body})
    return web.json_response({"file_info": f"FILE_{len(STATE['files'])}"})


async def send_message(request: web.Request) -> web.Response:
    body = await request.json()
    STATE["messages"].append({"openid": request.match_info["openid"], "body": body,
                              "auth": request.headers.get("Authorization", ""),
                              "appid": request.headers.get("X-Union-Appid", "")})
    return web.json_response({"id": f"M{len(STATE['messages'])}", "timestamp": int(time.time())})


async def received(request: web.Request) -> web.Response:
    return web.json_response({"messages": STATE["messages"], "files": STATE["files"],
                              "events": STATE["events"], "token_calls": STATE["token_calls"]})


async def reset(request: web.Request) -> web.Response:
    STATE["messages"].clear()
    STATE["files"].clear()
    STATE["events"] = 0
    STATE["token_calls"] = 0
    return web.json_response({"ok": True})


def make_app() -> web.Application:
    app = web.Application()
    app.router.add_post("/app/getAppAccessToken", token)
    app.router.add_get("/gateway", gateway)
    app.router.add_get("/users/@me", me)
    app.router.add_get("/ws", ws_handler)
    app.router.add_post("/_push", push)
    app.router.add_get("/_received", received)
    app.router.add_post("/_reset", reset)
    app.router.add_post("/v2/users/{openid}/files", upload)
    app.router.add_post("/v2/users/{openid}/messages", send_message)
    return app


if __name__ == "__main__":
    web.run_app(make_app(), host="127.0.0.1",
                port=int(os.getenv("MOCK_OFFICIAL_PORT", "18081")), print=None)
