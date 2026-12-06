"""FastAPI 应用：设置面板 API + 机器人生命周期管理。"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import LOG_DIR, ROOT, store
from .llm import LLMClient, LLMError
from .media import StickerLibrary, TTSEngine
from .persona import PRESETS, preview_reply
from .qq.brain import Brain
from .qq.onebot import OneBotClient, probe

VERSION = "1.0.0"
PLUGIN_ID = "qq-ai-assistant"
UI_DIR = ROOT / "ui"

LOG_DIR.mkdir(parents=True, exist_ok=True)
logs: deque = deque(maxlen=800)
_log_seq = 0


def log(level: str, msg: str) -> None:
    global _log_seq
    _log_seq += 1
    stamp = time.strftime("%H:%M:%S")
    entry = {"id": _log_seq, "t": stamp, "level": level, "msg": msg}
    logs.append(entry)
    handler = logging.getLogger("qqassistant")
    handler.log({"ok": 20, "info": 20, "warn": 30, "error": 40}.get(level, 20), msg)


_file_handler = logging.FileHandler(LOG_DIR / "bot.log", encoding="utf-8")
_file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.getLogger("qqassistant").addHandler(_file_handler)
logging.getLogger("qqassistant").setLevel(logging.INFO)


class Supervisor:
    """机器人实例：Brain + OneBotClient，可热重启。"""

    def __init__(self) -> None:
        self.brain: Brain | None = None
        self.client: OneBotClient | None = None
        self.started_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return bool(self.client and self.client.state.status in ("online", "connecting"))

    async def start(self) -> dict:
        async with self._lock:
            if self.running:
                return self.status()
            cfg = store.load()
            if not cfg.qq.ws_url:
                raise HTTPException(400, "请先填写协议端地址")
            brain = Brain(log)
            client = OneBotClient(
                ws_url=cfg.qq.ws_url,
                http_url=cfg.qq.http_url,
                access_token=cfg.qq.access_token,
                on_event=brain.handle,
                on_log=log,
            )
            brain.attach(client)
            self.brain, self.client = brain, client
            await client.start()
            self.started_at = time.time()
            log("info", "机器人已启动（普通聊天模式）")
            return self.status()

    async def stop(self) -> dict:
        async with self._lock:
            if self.client:
                await self.client.stop()
                log("info", "机器人已停止")
            self.client = None
            self.brain = None
            self.started_at = 0.0
            return self.status()

    async def restart(self) -> dict:
        await self.stop()
        await asyncio.sleep(0.2)
        return await self.start()

    def status(self) -> dict:
        cfg = store.load()
        st = self.client.state if self.client else None
        return {
            "running": self.running,
            "status": st.status if st else "stopped",
            "self_id": st.self_id if st else "",
            "nickname": st.nickname if st else "",
            "last_error": st.last_error if st else "",
            "reconnects": st.reconnects if st else 0,
            "actions_sent": st.actions_sent if st else 0,
            "events_received": st.events_received if st else 0,
            "ws_url": cfg.qq.ws_url,
            "account": cfg.qq.account,
            "mode": "chat",
            "work_mode_enabled": False,
            "stats": self.brain.stats.snapshot() if self.brain else {},
            "uptime_sec": int(time.time() - self.started_at) if self.started_at else 0,
        }


sup = Supervisor()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = store.load()
    log("info", f"QQ AI 助手 v{VERSION} 已就绪（设置面板 http://127.0.0.1:8765）")
    if cfg.qq.auto_connect and cfg.qq.ws_url and (cfg.qq.account or cfg.qq.login_mode == "qrcode"):
        try:
            await sup.start()
        except Exception as exc:
            log("warn", f"自动连接失败：{exc}")
    yield
    await sup.stop()


app = FastAPI(title="QQ AI 助手", version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])
app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")


# --------------------------------------------------------------------------- #
# 页面
# --------------------------------------------------------------------------- #
@app.get("/")
async def index():
    return FileResponse(UI_DIR / "index.html")


@app.get("/api/meta")
async def meta():
    cfg = store.load()
    return {
        "version": VERSION,
        "plugin_id": PLUGIN_ID,
        "mode": "chat",
        "work_mode_enabled": False,
        "personas": [{k: v for k, v in p.items() if k != "prompt"} for p in PRESETS],
        "tts": TTSEngine().status(),
        "stickers": StickerLibrary(cfg.capability.sticker_dir).count(),
        "python": sys.version.split()[0],
    }


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
@app.get("/api/config")
async def get_config():
    return store.public()


@app.post("/api/config")
async def save_config(request: Request):
    patch = await request.json()
    try:
        store.update(patch)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    log("info", "配置已保存")
    return {"ok": True, "config": store.public()}


@app.post("/api/config/verify")
async def verify(request: Request):
    """设置页「确认」按钮：校验账号 → 试模型 → 试协议端，全部通过则自动上线。"""
    patch = await request.json()
    try:
        cfg = store.update(patch)
    except ValueError as exc:
        raise HTTPException(422, str(exc))

    steps = []

    # 1) 账号信息
    account_ok = bool(cfg.qq.account) and cfg.qq.account.isdigit()
    steps.append({
        "name": "QQ 账号",
        "ok": account_ok,
        "detail": f"{cfg.qq.account}" if account_ok else "请填写 5~12 位数字 QQ 号",
    })
    if cfg.qq.login_mode == "password":
        steps.append({
            "name": "登录凭据",
            "ok": bool(cfg.qq.password),
            "detail": "已加密保存到本地" if cfg.qq.password else "请填写密码，或改用扫码登录",
        })

    # 2) 模型
    llm = LLMClient(cfg.ai, cfg.persona)
    model_res = await llm.test()
    steps.append({
        "name": "模型接口",
        "ok": bool(model_res.get("ok")),
        "detail": (f"{cfg.ai.model} · {model_res.get('latency_ms', 0)}ms · {model_res.get('message', '')[:40]}"
                   if model_res.get("ok") else
                   f"{model_res.get('message')}（可先用离线演示模式）"),
        "soft": True,
    })

    # 3) 协议端
    qq_res = await probe(cfg.qq.ws_url, cfg.qq.access_token)
    steps.append({
        "name": "QQ 协议端",
        "ok": bool(qq_res.get("ok")),
        "detail": (f"已连通 {qq_res.get('nickname', '')} {qq_res.get('self_id', '')}".strip()
                   if qq_res.get("ok") else
                   f"{qq_res.get('message')} · 请先启动 NapCat 并开启 WebSocket"),
    })

    hard_ok = all(s["ok"] for s in steps if not s.get("soft"))
    started = False
    if qq_res.get("ok"):
        try:
            await sup.restart()
            started = True
            steps.append({"name": "启动机器人", "ok": True, "detail": "消息通道已上线"})
        except Exception as exc:
            steps.append({"name": "启动机器人", "ok": False, "detail": str(exc)[:160]})
    return {"ok": hard_ok, "steps": steps, "started": started, "status": sup.status()}


@app.post("/api/llm/test")
async def llm_test():
    cfg = store.load()
    return await LLMClient(cfg.ai, cfg.persona).test()


@app.post("/api/qq/probe")
async def qq_probe():
    cfg = store.load()
    return await probe(cfg.qq.ws_url, cfg.qq.access_token)


@app.post("/api/persona/preview")
async def persona_preview(request: Request):
    body = await request.json()
    cfg = store.load()
    persona = cfg.persona.model_copy(deep=True)
    for k, v in (body or {}).items():
        if k in persona.model_fields:
            setattr(persona, k, v)
    return preview_reply(persona)


@app.post("/api/chat/test")
async def chat_test(request: Request):
    """在设置面板里直接试聊，验证人格 + 模型这条链路。"""
    body = await request.json()
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "请输入内容")
    cfg = store.load()
    history = [{"role": m["role"], "content": m["content"]}
               for m in body.get("history", [])][-8:]
    llm = LLMClient(cfg.ai, cfg.persona)
    try:
        result = await llm.chat(text, history=history)
    except LLMError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=200)
    return {"ok": True, "text": result.text, "model": result.model,
            "latency_ms": result.latency_ms, "offline": result.offline}


# --------------------------------------------------------------------------- #
# 运行控制
# --------------------------------------------------------------------------- #
@app.get("/api/status")
async def status():
    return sup.status()


@app.post("/api/bot/start")
async def bot_start():
    try:
        return await sup.start()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, str(exc))


@app.post("/api/bot/stop")
async def bot_stop():
    return await sup.stop()


@app.post("/api/bot/restart")
async def bot_restart():
    return await sup.restart()


@app.post("/api/bot/reset")
async def bot_reset(request: Request):
    key = None
    try:
        body = await request.json()
        key = body.get("session")
    except Exception:
        pass
    n = sup.brain.clear_session(key) if sup.brain else 0
    log("info", f"已清空对话记忆（{n} 段会话）")
    return {"ok": True, "cleared": n}


@app.get("/api/logs")
async def get_logs(since: int = 0):
    items = [x for x in logs if x["id"] > since]
    return {"items": items, "last": logs[-1]["id"] if logs else since}


@app.get("/api/activity")
async def activity():
    if not sup.brain:
        return {"items": []}
    return {"items": list(sup.brain.stats.recent)}


@app.get("/api/personas")
async def personas():
    return {"items": PRESETS}
