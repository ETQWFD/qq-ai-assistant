"""主动分享 & 自带创作 端到端测试（OneBot 假协议端 + 假模型）。

    python tests/test_proactive.py
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
APP = "http://127.0.0.1:45348"
MOCK = "http://127.0.0.1:3001"
LLM_PORT = os.getenv("MOCK_LLM_PORT", "18090")
LLM = f"http://127.0.0.1:{LLM_PORT}/v1"
FRIEND = 20002

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


def wait(cond, timeout: float = 15.0, interval: float = 0.3):
    end = time.time() + timeout
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(interval)
    return None


def post(path: str, body: dict | None = None, base: str = APP):
    return httpx.post(base + path, json=body or {}, timeout=40)


def get(path: str, base: str = APP):
    return httpx.get(base + path, timeout=30)


def received() -> list[dict]:
    return list(CAPTURED)


def text_of(action: dict) -> str:
    return "".join(s.get("data", {}).get("text", "")
                   for s in action.get("params", {}).get("message", [])
                   if isinstance(s, dict) and s.get("type") == "text")


def types_of(action: dict) -> list[str]:
    return [s.get("type") for s in action.get("params", {}).get("message", []) if isinstance(s, dict)]


CAPTURED: list[dict] = []


def _start_stub() -> None:
    """只起一个最小 OneBot 协议端（:3001），避免和其它 mock 抢端口。"""
    async def ws_handler(request):
        ws = web.WebSocketResponse(max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            echo, action = data.get("echo"), data.get("action")
            if action == "get_login_info":
                payload = {"status": "ok", "retcode": 0, "echo": echo,
                           "data": {"user_id": 10001, "nickname": "测试号"}}
            elif action in ("send_private_msg", "send_group_msg"):
                CAPTURED.append(data)
                payload = {"status": "ok", "retcode": 0, "echo": echo,
                           "data": {"message_id": int(time.time() * 1000)}}
            else:
                payload = {"status": "ok", "retcode": 0, "echo": echo, "data": None}
            await ws.send_str(json.dumps(payload))
        return ws

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        app = web.Application()
        app.router.add_get("/", ws_handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", 3001).start())
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()


def main() -> int:
    try:
        get("/api/meta")
    except Exception:
        print("设置面板未运行，先执行：python run.py --no-browser")
        return 2

    _start_stub()
    try:
        if not wait(lambda: _port_open(3001), timeout=10):
            print("假协议端没起来")
            return 2

        # ---------- 1. 切到 OneBot 并打开主动分享 ---------- #
        r = post("/api/config", {
            "qq": {"platform": "onebot", "account": "10001", "login_mode": "qrcode",
                   "ws_url": "ws://127.0.0.1:3001", "http_url": "http://127.0.0.1:3000",
                   "auto_connect": True, "private_enabled": True, "groups_enabled": False},
            "ai": {"base_url": LLM, "api_key": "test-key", "model": "mock-model",
                   "temperature": 0.8, "max_tokens": 256},
            "persona": {"preset_id": "warm", "nickname": "小满", "tone": 80},
            "capability": {"voice_reply": False, "sticker_generate": True, "sticker_reply": True},
            "media": {"send_image": True, "send_video": True},
            "memory": {"enabled": True},
        })
        check("切回 OneBot 配置", r.status_code == 200, str(r.status_code))
        CAPTURED.clear()
        post("/api/bot/restart")
        check("机器人在线", bool(wait(lambda: get("/api/status").json()["status"] == "online", timeout=15)))

        r = post("/api/proactive", {"enabled": True, "target": str(FRIEND), "interval_min": 999,
                                    "daily_max": 5, "quiet_start": "00:00", "quiet_end": "00:00",
                                    "share_videos": True, "share_images": True,
                                    "generate_when_empty": True, "idle_ping_hours": 0})
        check("主动分享设置保存", r.status_code == 200 and r.json()["config"]["enabled"], "")

        # ---------- 2. 分享一条视频链接 ---------- #
        before = len(received())
        item = post("/api/share", {"kind": "video", "title": "巷子口的晚霞",
                                   "url": "https://example.com/v/123",
                                   "note": "拍得很安静"}).json()["item"]
        check("分享库可入库", bool(item.get("id")), item.get("id", ""))

        res = post("/api/proactive/fire").json()
        check("手动触发成功", bool(res.get("ok")), str(res)[:80])
        wait(lambda: len(received()) > before, timeout=15)
        actions = received()[before:]
        blob = " ".join(text_of(a) for a in actions)
        check("发出的消息带上了链接", "example.com/v/123" in blob, blob[:80])
        check("发出的是私聊给指定的人", bool(actions) and actions[0]["action"] == "send_private_msg"
              and str(actions[0]["params"].get("user_id")) == str(FRIEND), "")

        # ---------- 3. 已发标记 ---------- #
        items = get("/api/share").json()["items"]
        sent = [x for x in items if x["id"] == item["id"]]
        check("分享后标记已发送", bool(sent) and sent[0]["sent_at"] > 0, "")

        # ---------- 4. 没素材时自己来一句 ---------- #
        post("/api/proactive", {"generate_when_empty": False, "idle_ping_hours": 0,
                                "enabled": True, "target": str(FRIEND)})
        before = len(received())
        res = post("/api/proactive/fire").json()
        check("空库也能主动打招呼", bool(res.get("ok")), str(res)[:60])
        check("打了招呼就有人收到", bool(wait(lambda: len(received()) > before, timeout=12)), "")

        # ---------- 5. 自带表情包 ---------- #
        r = post("/api/creator/sticker", {"text": "累瘫了", "mood": "tired"}).json()
        check("自带表情包生成", bool(r.get("path")) and Path(r["path"]).exists()
              and Path(r["path"]).stat().st_size > 1024, r.get("path", ""))

        # ---------- 6. 自带视频（图片运镜） ---------- #
        r = post("/api/creator/video", {"prompt": ""})
        body = r.json()
        clip = Path(body.get("path", "")) if body.get("path") else None
        ok = bool(clip and clip.exists() and clip.stat().st_size > 2048)
        check("自带视频生成", ok, f"{body.get('source')} {body.get('path')}")
        if ok:
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                    "format=duration", "-of", "json", str(clip)],
                                   capture_output=True, text=True)
            dur = 0.0
            try:
                dur = float(json.loads(probe.stdout)["format"]["duration"])
            except Exception:
                pass
            check("视频时长像样", 2.5 <= dur <= 8.0, f"{dur:.1f}s")

        # ---------- 7. 删除 ---------- #
        r = httpx.delete(f"{APP}/api/share/{item['id']}", timeout=20)
        check("分享库可删除", r.status_code == 200, str(r.status_code))

        # ---------- 8. 看门狗把掉线的机器人拉回来 ---------- #
        post("/api/bot/stop")
        check("手动停掉机器人", get("/api/status").json()["status"] == "stopped", "")
        back = wait(lambda: get("/api/status").json()["status"] == "online", timeout=75, interval=3)
        check("看门狗自动拉回在线", bool(back), "30s 内自动重连")

    finally:
        pass

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} 项通过")
    if passed != len(results):
        for name, ok, detail in results:
            if not ok:
                print(f"  · 失败：{name} {detail}")
        return 1
    return 0


def _port_open(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


if __name__ == "__main__":
    sys.exit(main())
