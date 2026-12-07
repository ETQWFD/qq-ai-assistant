"""端到端测试：真实 HTTP/WS 链路（假协议端 + 假模型），不碰真 QQ。

    python tests/test_e2e.py

覆盖：私聊/群聊、去重、指令、记忆落库与重启保留、语音、图片、视频、AI 画图、日志脱敏。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
APP = "http://127.0.0.1:45348"
MOCK = "http://127.0.0.1:3001"
LLM_PORT = os.getenv("MOCK_LLM_PORT", "18090")
LLM = f"http://127.0.0.1:{LLM_PORT}/v1"
USER = 20002
GROUP = 30003

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


def wait(cond, timeout: float = 15.0, interval: float = 0.3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = cond()
        if v:
            return v
        time.sleep(interval)
    return None


def post(path: str, body: dict | None = None, base: str = APP):
    return httpx.post(base + path, json=body or {}, timeout=40)


def get(path: str, base: str = APP):
    return httpx.get(base + path, timeout=20)


def cfg_patch(patch: dict) -> dict:
    return post("/api/config", patch).json().get("config", {})


def count() -> int:
    try:
        return len(get("/_received", MOCK).json()["items"])
    except Exception:
        return 0


def received() -> list[dict]:
    try:
        return get("/_received", MOCK).json()["items"]
    except Exception:
        return []


def seg_types(action: dict) -> list[str]:
    return [s.get("type") for s in action.get("params", {}).get("message", []) if isinstance(s, dict)]


def text_of(action: dict) -> str:
    return "".join(s.get("data", {}).get("text", "") for s in action.get("params", {}).get("message", [])
                   if isinstance(s, dict) and s.get("type") == "text")


def push(body: dict) -> None:
    post("/_send", body, base=MOCK)


def private(text: str, mid: int, uid: int = USER) -> None:
    push({"message_type": "private", "user_id": uid, "message_id": mid,
          "message": [{"type": "text", "data": {"text": text}}],
          "sender": {"nickname": "阿澈"}})


def session_of(prefix: str) -> dict | None:
    for s in get("/api/memory/sessions").json()["items"]:
        if s["key"].startswith(prefix):
            return s
    return None


def main() -> int:
    try:
        get("/api/meta")
    except Exception:
        print("设置面板未运行，先执行：python run.py --no-browser")
        return 2

    mock = None
    if not _ok(MOCK + "/_health"):
        mock = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_server.py")], cwd=str(ROOT),
                                env={**os.environ, "MOCK_LLM_PORT": LLM_PORT})
    try:
        if not wait(lambda: _ok(MOCK + "/_health"), timeout=10):
            print("假协议端没起来")
            return 2
        post("/_reset", base=MOCK)
        time.sleep(0.5)

        # ---------- 1. 配置与启动 ---------- #
        r = post("/api/config", {
            "qq": {"platform": "onebot", "account": "10001", "login_mode": "qrcode", "ws_url": "ws://127.0.0.1:3001",
                   "http_url": "http://127.0.0.1:3000", "auto_connect": True,
                   "private_enabled": True, "groups_enabled": True, "group_need_at": True,
                   "reply_delay_ms": 60},
            "ai": {"base_url": LLM, "api_key": "test-key", "model": "mock-model",
                   "temperature": 0.8, "max_tokens": 256},
            "persona": {"preset_id": "warm", "nickname": "小助手", "tone": 55},
            "capability": {"voice_reply": False, "voice_probability": 0, "image_understand": True,
                           "sticker_reply": False, "split_long": True},
            "image_gen": {"enabled": True, "base_url": LLM, "api_key": "test-key",
                          "model": "mock-image", "size": "512x512"},
            "media": {"send_image": True, "send_video": True},
            "memory": {"enabled": True, "auto_facts": True, "summarize_after": 6,
                       "max_context": 12, "persist": True},
        })
        check("配置保存", r.status_code == 200, f"HTTP {r.status_code}")

        r = post("/api/bot/restart")
        check("机器人启动", r.status_code == 200 and r.json()["status"] in ("online", "connecting"),
              r.json().get("status", ""))
        check("协议端握手", bool(wait(lambda: _clients() >= 1, timeout=12)), f"clients={_clients()}")

        # ---------- 2. 私聊文字 ---------- #
        private("今天加班到十点，好累", 9001)
        wait(lambda: count() >= 1, timeout=18)
        items = received()
        text = text_of(items[0]) if items else ""
        check("私聊收到文字回复", bool(text), text[:50])
        seen = get("/_received", MOCK).json().get("persona_seen", 0)
        check("回复走了人格链路", seen >= 1, f"系统提示注入 {seen} 次")
        check("回复含用户原话", "加班" in text, "")

        # ---------- 3. 去重 ---------- #
        before = count()
        private("今天加班到十点，好累", 9001)
        time.sleep(1.6)
        check("重复 message_id 不重复回复", count() == before, f"{before} → {count()}")

        # ---------- 4. 群聊 @ 门禁 ---------- #
        before = count()
        push({"message_type": "group", "group_id": GROUP, "user_id": 20003, "message_id": 9002,
              "message": [{"type": "text", "data": {"text": "群里的普通消息"}}],
              "sender": {"nickname": "群友"}})
        time.sleep(1.5)
        check("群里没 @ 不插话", count() == before, f"actions={count()}")

        push({"message_type": "group", "group_id": GROUP, "user_id": 20003, "message_id": 9003,
              "message": [{"type": "at", "data": {"qq": "10001"}},
                          {"type": "text", "data": {"text": " 你怎么看"}}],
              "sender": {"nickname": "群友"}})
        check("群里 @ 后回复", bool(wait(lambda: count() > before, timeout=18)), "")

        # ---------- 5. 指令 ---------- #
        before = count()
        private("/重置", 9004)
        check("内置指令 /重置", bool(wait(lambda: count() > before, timeout=12)), "")

        # ---------- 6. 记忆点自动提取 ---------- #
        before = count()
        private("我叫小明，我住在杭州，我喜欢喝咖啡", 9005)
        wait(lambda: count() > before, timeout=18)
        sess = wait(lambda: session_of("private:20002"), timeout=8)
        facts = get(f"/api/memory/sessions/{sess['id']}").json()["facts"] if sess else []
        joined = " | ".join(f["content"] for f in facts)
        check("自动记下称呼/城市/喜好", ("小明" in joined and "杭州" in joined and "咖啡" in joined), joined[:60])

        # ---------- 7. 语音 ---------- #
        cfg_patch({"capability": {"voice_reply": True, "voice_probability": 100}})
        before = count()
        private("用小满的声音跟我说句话", 9006)
        got = wait(lambda: count() > before, timeout=45)
        items = received()
        kinds = seg_types(items[-1]) if items else []
        check("语音消息发送", bool(got) and "record" in kinds, f"segments={kinds}")

        # ---------- 8. 图片（媒体库） ---------- #
        cfg_patch({"capability": {"voice_reply": False, "voice_probability": 0}})
        before = count()
        private("发张图给我看看", 9007)
        wait(lambda: count() > before, timeout=25)
        time.sleep(1.2)
        kinds = [k for it in received()[before:] for k in seg_types(it)]
        check("图片消息发送", "image" in kinds, f"segments={kinds}")

        # ---------- 9. 视频 ---------- #
        before = count()
        private("来段视频", 9008)
        wait(lambda: count() > before, timeout=25)
        time.sleep(1.2)
        kinds = [k for it in received()[before:] for k in seg_types(it)]
        check("视频消息发送", "video" in kinds, f"segments={kinds}")

        # ---------- 10. AI 画图 ---------- #
        before = count()
        private("画一只橘猫", 9009)
        wait(lambda: count() > before, timeout=30)
        time.sleep(1.5)
        kinds = [k for it in received()[before:] for k in seg_types(it)]
        gen_calls = get("/_received", MOCK).json().get("gen_calls", 0)
        check("AI 画图并发送", "image" in kinds and gen_calls >= 1,
              f"segments={kinds} gen_calls={gen_calls}")

        # ---------- 11. 记忆持久化 ---------- #
        sess = session_of("private:20002")
        before_msgs = get(f"/api/memory/sessions/{sess['id']}").json()["messages"]
        check("记忆已落库", len(before_msgs) >= 6, f"{len(before_msgs)} 条")

        post("/api/bot/restart")
        check("重启后重新上线", bool(wait(lambda: _clients() >= 1, timeout=15)), "")
        after = get(f"/api/memory/sessions/{sess['id']}").json()["messages"]
        check("重启后记忆不丢", len(after) == len(before_msgs), f"{len(before_msgs)} → {len(after)}")

        before_n = len(after)
        before = count()
        private("还记得我叫什么吗", 9010)
        wait(lambda: count() > before, timeout=18)
        time.sleep(0.6)
        now_n = len(get(f"/api/memory/sessions/{sess['id']}").json()["messages"])
        check("新消息继续追加记忆", now_n >= before_n + 2, f"{before_n} → {now_n}")

        # ---------- 12. 手动记忆点 ---------- #
        r = post("/api/memory/facts", {"session_id": sess["id"], "content": "下个月要考试"})
        check("手动添加记忆点", r.status_code == 200 and any(
            f["content"] == "下个月要考试" for f in r.json()["facts"]), "")

        # ---------- 13. 统计与日志 ---------- #
        st = get("/api/status").json()
        s = st["stats"]
        check("统计已累计", s.get("replied", 0) >= 5 and s.get("images_sent", 0) >= 2
              and s.get("videos_sent", 0) >= 1 and s.get("voice_sent", 0) >= 1,
              json.dumps({k: s.get(k) for k in ("received", "replied", "voice_sent",
                                                "images_sent", "videos_sent")}, ensure_ascii=False))
        logs = get("/api/logs?since=0").json()["items"]
        check("日志有记录", len(logs) > 8, f"{len(logs)} 条")
        check("日志无明文密钥", all("test-key" not in x["msg"] for x in logs), "")

        # ---------- 14. 清空记忆 ---------- #
        post(f"/api/memory/sessions/{sess['id']}/clear")
        cleared = get(f"/api/memory/sessions/{sess['id']}").json()
        check("清空记忆生效", len(cleared["messages"]) == 0 and not cleared["facts"],
              f"messages={len(cleared['messages'])} facts={len(cleared['facts'])}")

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


if __name__ == "__main__":
    sys.exit(main())
