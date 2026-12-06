"""端到端测试：真实 HTTP/WS 链路（假协议端 + 假模型），不碰真 QQ。

    python tests/test_e2e.py

覆盖：私聊回复、重复消息去重、群聊 @ 门禁、/重置 指令、日志与统计。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
APP = "http://127.0.0.1:8765"
MOCK = "http://127.0.0.1:3001"
LLM = "http://127.0.0.1:18080/v1"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


def wait(cond, timeout: float = 12.0, interval: float = 0.25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = cond()
        if value:
            return value
        time.sleep(interval)
    return None


def post(path: str, body: dict | None = None):
    return httpx.post(APP + path, json=body or {}, timeout=40)


def main() -> int:
    # 0. 依赖服务
    try:
        httpx.get(APP + "/api/meta", timeout=3)
    except Exception:
        print("设置面板未运行，先启动：python run.py --no-browser")
        return 2

    mock = None
    if not _ok(MOCK + "/_health"):
        mock = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_server.py")],
                                cwd=str(ROOT))
    try:
        if not wait(lambda: _ok(MOCK + "/_health"), timeout=10):
            print("假协议端没起来")
            return 2
        httpx.post(MOCK + "/_reset", timeout=5)

        # 1. 写入测试配置并启动
        cfg = httpx.get(APP + "/api/config", timeout=5).json()
        patch = {
            "qq": {
                "account": "10001",
                "login_mode": "qrcode",
                "ws_url": "ws://127.0.0.1:3001",
                "http_url": "http://127.0.0.1:3000",
                "auto_connect": True,
                "private_enabled": True,
                "groups_enabled": True,
                "group_need_at": True,
                "reply_delay_ms": 80,
            },
            "ai": {
                "base_url": LLM,
                "api_key": "test-key",
                "model": "mock-model",
                "temperature": 0.8,
                "max_tokens": 256,
            },
            "persona": {"preset_id": "warm", "nickname": "小助手", "tone": 55},
            "capability": {"voice_reply": False, "image_understand": True,
                           "sticker_reply": False, "split_long": True},
        }
        r = post("/api/config", patch)
        check("配置保存", r.status_code == 200, f"HTTP {r.status_code}")

        r = post("/api/bot/restart")
        check("机器人启动", r.status_code == 200 and r.json()["status"] in ("online", "connecting"),
              r.json().get("status", ""))

        online = wait(lambda: _ok(MOCK + "/_health") and _clients() >= 1, timeout=12)
        check("协议端握手", bool(online), f"clients={_clients() if online else 0}")

        # 2. 私聊
        payload = {
            "message_type": "private", "user_id": 20002, "message_id": 9001,
            "message": [{"type": "text", "data": {"text": "今天加班到十点，好累"}}],
            "sender": {"nickname": "测试同学"},
        }
        httpx.post(MOCK + "/_send", json=payload, timeout=5)
        got = wait(lambda: _count() >= 1, timeout=15)
        items = httpx.get(MOCK + "/_received", timeout=5).json()["items"]
        text = _text_of(items[0]) if items else ""
        check("私聊收到回复", bool(got), text[:60])
        check("回复走了人格链路", "人格已加载" in text, text[:60])
        check("回复内容含用户原话", "加班" in text, text[:60])

        # 3. 去重
        before = _count()
        httpx.post(MOCK + "/_send", json=payload, timeout=5)
        time.sleep(1.8)
        check("重复 message_id 不重复回复", _count() == before, f"{before} → {_count()}")

        # 4. 群聊 @ 门禁
        before = _count()
        httpx.post(MOCK + "/_send", json={
            "message_type": "group", "group_id": 30003, "user_id": 20002,
            "message_id": 9002,
            "message": [{"type": "text", "data": {"text": "群里的普通消息"}}],
            "sender": {"nickname": "群友"},
        }, timeout=5)
        time.sleep(1.6)
        check("群里没 @ 不插话", _count() == before, f"actions={_count()}")

        httpx.post(MOCK + "/_send", json={
            "message_type": "group", "group_id": 30003, "user_id": 20002,
            "message_id": 9003,
            "message": [
                {"type": "at", "data": {"qq": "10001"}},
                {"type": "text", "data": {"text": " 你怎么看"}},
            ],
            "sender": {"nickname": "群友"},
        }, timeout=5)
        got = wait(lambda: _count() > before, timeout=15)
        items = httpx.get(MOCK + "/_received", timeout=5).json()["items"]
        check("群里 @ 后回复", bool(got), _text_of(items[-1])[:50] if items else "")

        # 5. /重置
        before = _count()
        httpx.post(MOCK + "/_send", json={
            "message_type": "private", "user_id": 20002, "message_id": 9004,
            "message": [{"type": "text", "data": {"text": "/重置"}}],
            "sender": {"nickname": "测试同学"},
        }, timeout=5)
        got = wait(lambda: _count() > before, timeout=10)
        items = httpx.get(MOCK + "/_received", timeout=5).json()["items"]
        check("内置指令 /重置", bool(got), _text_of(items[-1])[:40] if items else "")

        # 6. 统计与日志
        st = httpx.get(APP + "/api/status", timeout=5).json()
        check("统计已累计", st["stats"].get("replied", 0) >= 2 and st["stats"].get("received", 0) >= 3, json.dumps(
            {k: st["stats"].get(k) for k in ("received", "replied", "failed")}, ensure_ascii=False))
        logs = httpx.get(APP + "/api/logs?since=0", timeout=5).json()["items"]
        check("日志有记录", len(logs) > 5, f"{len(logs)} 条")
        check("日志无明文密钥", all("test-key" not in x["msg"] for x in logs))

        # 7. 离线演示模式
        httpx.post(APP + "/api/config", json={"ai": {"api_key": "••••••••"}})
        post("/api/bot/stop")
    finally:
        if mock is not None:
            mock.terminate()
            try:
                mock.wait(timeout=5)
            except Exception:
                mock.kill()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} 项通过")
    return 0 if passed == len(results) else 1


def _ok(url: str) -> bool:
    try:
        return httpx.get(url, timeout=1.5).status_code == 200
    except Exception:
        return False


def _clients() -> int:
    try:
        return httpx.get(MOCK + "/_health", timeout=2).json().get("clients", 0)
    except Exception:
        return 0


def _count() -> int:
    try:
        return len(httpx.get(MOCK + "/_received", timeout=2).json()["items"])
    except Exception:
        return 0


def _text_of(action: dict) -> str:
    segs = action.get("params", {}).get("message", [])
    return "".join(s.get("data", {}).get("text", "") for s in segs
                   if isinstance(s, dict) and s.get("type") == "text")


if __name__ == "__main__":
    sys.exit(main())
