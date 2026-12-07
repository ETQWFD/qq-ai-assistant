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
import os
import time
from typing import Any

from aiohttp import web

STATE: dict[str, Any] = {"clients": set(), "received": [], "sent": [], "self_id": 10001, "gen_calls": 0, "persona_seen": 0}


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
    return web.json_response({"items": STATE["received"], "sent": STATE["sent"],
                              "gen_calls": STATE["gen_calls"],
                              "persona_seen": STATE["persona_seen"]})


async def reset(request: web.Request) -> web.Response:
    STATE["received"].clear()
    STATE["sent"].clear()
    STATE["gen_calls"] = 0
    STATE["persona_seen"] = 0
    return web.json_response({"ok": True})


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "clients": len(STATE["clients"])})


def _tiny_png() -> str:
    import base64
    import io
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (256, 256), (255, 222, 186))
    ImageDraw.Draw(img).ellipse((60, 60, 196, 196), fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


TINY_PNG = _tiny_png()


async def image_generations(request: web.Request) -> web.Response:
    if not request.headers.get("Authorization"):
        return web.json_response({"error": {"message": "missing api key"}}, status=401)
    STATE["gen_calls"] += 1
    body = await request.json()
    return web.json_response({
        "created": int(time.time()),
        "data": [{"b64_json": TINY_PNG, "revised_prompt": body.get("prompt", "")}],
    })


async def completions(request: web.Request) -> web.Response:
    if not request.headers.get("Authorization"):
        return web.json_response({"error": {"message": "missing api key"}}, status=401)
    body = await request.json()
    messages = body.get("messages") or []
    system = next((m["content"] for m in messages if m.get("role") == "system"), "")
    user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    if isinstance(user, list):
        user = "".join(p.get("text", "") for p in user if isinstance(p, dict))

    if "压缩成不超过 100 字的记忆摘要" in str(user):
        return web.json_response({
            "choices": [{"index": 0, "message": {"role": "assistant", "content":
                         "阿澈在杭州做设计，喜欢手冲咖啡；最近加班到很晚，周末朋友约去爬山。"},
                         "finish_reason": "stop"}],
            "model": body.get("model", "mock-model"),
        })

    if ("【怎么说话】" in str(system)) or ("硬性约束" in str(system)):
        STATE["persona_seen"] += 1
    user = str(user)
    if "加班" in user:
        content = "这个点才到家，辛苦了。加班到十点，那段路是不是特别长？先别急着收拾，坐一会儿。"
    elif "咖啡" in user:
        content = "手冲咖啡这个爱好挺好的，至少每天有一件事是给自己做的。你一般喝哪一支豆子？"
    elif "晚安" in user or "睡" in user:
        content = "那你快去洗漱，别又躺床上刷半小时手机。明天早起我可不负责叫你。"
    elif "图" in user:
        content = "喏，先给你看这张，今天的光特别好。"
    elif "画" in user:
        content = "画好了，橘猫本猫，勉强算及格吧。"
    elif "爬山" in user:
        content = "爬啊，不过你别又穿那双板鞋去。几点集合，我带点吃的。"
    else:
        content = "嗯，我在听。这事你更想让我陪你吐槽，还是想一起想想办法？"
    return web.json_response({
        "id": "chatcmpl-mock", "object": "chat.completion", "created": int(time.time()),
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
    app.router.add_post("/v1/images/generations", image_generations)
    return app


async def main() -> None:
    app = build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 3001).start()
    llm_port = int(os.getenv("MOCK_LLM_PORT", "18090"))
    await web.TCPSite(runner, "127.0.0.1", llm_port).start()
    print(f"mock 协议端 ws://127.0.0.1:3001  假模型 http://127.0.0.1:{llm_port}/v1")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
