"""QQ 开放平台官方机器人端到端测试（假开放平台 + 假模型），不碰真实腾讯接口。

    python tests/test_official.py

覆盖：取 token / 网关握手 / 陌生人拦截 / 配对码绑定 / 被动回复(msg_id+msg_seq) /
      图片 / 视频 / 语音 / 表情包（富媒体先上传再发）/ 记忆落库 / 人格注入。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
APP = "http://127.0.0.1:45348"
MOCK_PORT = os.getenv("MOCK_OFFICIAL_PORT", "18085")
MOCK = f"http://127.0.0.1:{MOCK_PORT}"
LLM_PORT = os.getenv("MOCK_LLM_PORT", "18090")
LLM = f"http://127.0.0.1:{LLM_PORT}/v1"
OWNER = "OWNER_OPENID"
STRANGER = "STRANGER_OPENID"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


def wait(cond, timeout: float = 15.0, interval: float = 0.25):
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
    return httpx.get(base + path, timeout=20)


def state() -> dict:
    try:
        return get("/_received", MOCK).json()
    except Exception:
        return {"messages": [], "files": [], "token_calls": 0}


def msgs() -> list[dict]:
    return state().get("messages", [])


def files() -> list[dict]:
    return state().get("files", [])


def push(text: str, user: str = OWNER, **extra) -> str:
    res = post("/_push", {"content": text, "user_openid": user, "username": "阿澈", **extra},
               base=MOCK)
    return res.json().get("id", "")


def last_content() -> str:
    items = msgs()
    return items[-1]["body"].get("content", "") if items else ""


def push_wait(text: str, user: str = OWNER, timeout: float = 20) -> None:
    before = len(msgs())
    push(text, user)
    wait(lambda: len(msgs()) > before, timeout=timeout)


def wait_files(ftype: int, since: int, timeout: float = 25) -> list[dict]:
    end = time.time() + timeout
    while time.time() < end:
        hit = [x for x in files()[since:] if int(x["body"].get("file_type", 0) or 0) == ftype]
        if hit:
            return hit
        time.sleep(0.3)
    return []

def main() -> int:
    try:
        get("/api/meta")
    except Exception:
        print("设置面板未运行，先执行：python run.py --no-browser")
        return 2

    spawned = []
    if not _healthy(MOCK + "/_received"):
        spawned.append(subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_official.py")],
                                        cwd=str(ROOT), env={**os.environ, "MOCK_OFFICIAL_PORT": MOCK_PORT}))
    if not _healthy(LLM.replace("/v1", "") + "/_health"):
        spawned.append(subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_server.py")],
                                        cwd=str(ROOT),
                                        env={**os.environ, "MOCK_LLM_PORT": LLM_PORT}))
    try:
        if not wait(lambda: _healthy(MOCK + "/_received"), timeout=12):
            print("假开放平台没起来")
            return 2
        wait(lambda: _healthy(LLM.replace("/v1", "") + "/_health"), timeout=12)
        post("/_reset", base=MOCK)
        post("/_reset", base=f"http://127.0.0.1:{LLM_PORT}")

        # ---------- 1. 配置官方机器人 ---------- #
        r = post("/api/config", {
            "qq": {"platform": "official", "app_id": "100000001", "app_secret": "test-secret",
                   "api_base": MOCK, "token_url": MOCK + "/app/getAppAccessToken",
                   "sandbox": False, "owner_only": True, "owner_id": "", "pair_code": "",
                   "auto_connect": True, "reply_delay_ms": 40,
                   "private_enabled": True, "groups_enabled": False},
            "ai": {"base_url": LLM, "api_key": "test-key", "model": "mock-model",
                   "temperature": 0.9, "max_tokens": 256},
            "persona": {"preset_id": "warm", "nickname": "小满", "tone": 80, "use_emoji": True},
            "capability": {"voice_reply": False, "voice_probability": 0, "image_understand": True,
                           "sticker_reply": True, "sticker_probability": 1.0,
                           "sticker_generate_probability": 1.0, "split_long": True},
            "image_gen": {"enabled": False, "base_url": LLM, "api_key": "test-key",
                          "model": "mock-image", "size": "512x512"},
            "media": {"send_image": True, "send_video": True},
            "memory": {"enabled": True, "auto_facts": True, "summarize_after": 8, "max_context": 12},
        })
        check("官方机器人配置保存", r.status_code == 200 and r.json()["config"]["qq"]["app_id"] == "100000001")
        check("AppSecret 只回掩码", "test-secret" not in r.text)

        r = post("/api/bot/restart")
        check("机器人启动", r.status_code == 200, str(r.status_code))
        ok = wait(lambda: get("/api/status").json().get("status") == "online", timeout=15)
        st = get("/api/status").json()
        check("网关握手 + READY", bool(ok), f"{st.get('status')} {st.get('nickname')}")
        check("取了 access_token", state().get("token_calls", 0) >= 1, f"calls={state().get('token_calls')}")

        # ---------- 2. 陌生人拦截 ---------- #
        before = len(msgs())
        push("你好，我是路人", STRANGER)
        time.sleep(2.2)
        hint = last_content() if len(msgs()) > before else ""
        check("未绑定时给陌生人回配对提示", ("配对" in hint or "面板" in hint), hint[:40] or "没有回复")

        # ---------- 3. 配对码绑定 ---------- #
        code = get("/api/status").json().get("pair_code", "")
        check("自动生成配对码", len(code) == 6 and code.isdigit(), code)
        push(code, OWNER)
        wait(lambda: len(msgs()) > before, timeout=12)
        check("配对码绑定成功", "绑定好了" in last_content(), last_content()[:40])
        check("绑定写入配置", get("/api/status").json().get("owner_id") == OWNER, "")

        # ---------- 4. 正常聊天 ---------- #
        before = len(msgs())
        push("今天加班到很晚，有点撑不住", OWNER)
        wait(lambda: len(msgs()) > before, timeout=20)
        body = msgs()[-1]["body"] if msgs() else {}
        check("私聊收到回复", bool(body.get("content")), str(body.get("content"))[:40])
        check("被动回复带 msg_id", bool(body.get("msg_id")), str(body.get("msg_id")))
        check("被动回复带 msg_seq", int(body.get("msg_seq") or 0) >= 1, str(body.get("msg_seq")))
        check("鉴权头是 QQBot token", msgs()[-1]["auth"].startswith("QQBot "), msgs()[-1]["auth"][:24])
        check("带了 AppID 头", msgs()[-1]["appid"] == "100000001", msgs()[-1]["appid"])
        persona = get("/_received", f"http://127.0.0.1:{LLM_PORT}").json().get("persona_seen", 0)
        check("回复走了人格链路", persona >= 1, f"{persona}")
        check("有情绪、不是冷冰冰的模板", any(w in last_content() for w in
                                        ["辛苦", "累", "抱", "歇", "陪", "别硬撑", "先", "嗯"]),
              last_content()[:50])

        # ---------- 5. 绑定后陌生人仍被拦 ---------- #
        before = len(msgs())
        push("那我也来聊两句", STRANGER)
        time.sleep(1.5)
        check("绑定后陌生人仍被拦", len(msgs()) == before, f"{before} → {len(msgs())}")

        # ---------- 6. 图片 ---------- #
        f0, m0 = len(files()), len(msgs())
        push("发张图给我看看")
        up = wait_files(1, f0)
        sent = msgs()[m0:] if len(msgs()) > m0 else []
        media_msg = [m for m in sent if int(m["body"].get("msg_type") or 0) == 7]
        check("图片已上传", bool(up), f"file_type={1 if up else '-'}")
        check("图片以富媒体消息发出", bool(media_msg) and bool(media_msg[-1]["body"].get("media", {}).get("file_info")),
              str(media_msg[-1]["body"].get("media") if media_msg else ""))

        # ---------- 7. 视频 ---------- #
        f0 = len(files())
        push("来段视频")
        up = wait_files(2, f0, timeout=40)
        check("视频已上传", bool(up), f"file_type={2 if up else '-'}")

        # ---------- 8. 语音 ---------- #
        post("/api/config", {"capability": {"voice_reply": True, "voice_probability": 100,
                                            "voice_name": "zh-CN-XiaoyiNeural"}})
        f0 = len(files())
        push("那你早点休息吧")
        up = wait_files(3, f0, timeout=30)
        check("语音合成并上传", bool(up), f"uploads={len(up)}")
        post("/api/config", {"capability": {"voice_reply": False, "voice_probability": 0}})

        # ---------- 9. 表情包 ---------- #
        start = len(files())
        push("哈哈哈哈哈笑死我了")
        hit = wait_files(1, start, timeout=20)
        names = [x["body"].get("file_name", "") for x in hit]
        check("情绪到点会补表情包", bool(hit), ",".join(names)[:60] or "没有表情包")

        # ---------- 10. 记忆 ---------- #
        push_wait("我叫阿澈，我在杭州做设计")
        sess = wait(lambda: any(s["key"] == f"private:{OWNER}"
                                for s in get("/api/memory/sessions").json()["items"]), timeout=10)
        check("记忆按 openid 落库", bool(sess), f"private:{OWNER}")

        # ---------- 11. 指令 ---------- #
        before = len(msgs())
        push("/重置", OWNER)
        wait(lambda: len(msgs()) > before, timeout=12)
        check("内置指令 /重置", len(msgs()) > before, "")

        # ---------- 12. 日志脱敏 ---------- #
        logs = get("/api/logs").json().get("items", [])
        blob = " ".join(x.get("msg", "") for x in logs)
        check("日志不打印 AppSecret", "test-secret" not in blob, "")

    finally:
        for p in spawned:
            p.terminate()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} 项通过")
    if passed != len(results):
        for name, ok, detail in results:
            if not ok:
                print(f"  · 失败：{name} {detail}")
        return 1
    return 0


def _healthy(url: str) -> bool:
    try:
        r = httpx.get(url, timeout=2)
        return r.status_code == 200
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
