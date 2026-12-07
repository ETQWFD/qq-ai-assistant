"""FastAPI 应用：设置面板 API + 机器人生命周期管理。"""
from __future__ import annotations

import asyncio
import base64
import logging
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import LOG_DIR, ROOT, store
from .llm import LLMClient, LLMError
from .media import StickerLibrary, TTSEngine
from .media_lib import ImageGenerator, MediaLibrary
from .memory import memory
from .persona import PRESETS, preview_reply
from .qq.brain import Brain
from .qq.official import OfficialBot, probe_official
from .qq.onebot import OneBotClient, probe

VERSION = "1.2.0"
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


def _ensure_pair_code(cfg) -> str:
    """官方机器人「只跟自己聊」：没有绑定对象时生成 6 位配对码，面板可见。"""
    if not cfg.qq.owner_only or cfg.qq.owner_id:
        return cfg.qq.pair_code
    if cfg.qq.pair_code:
        return cfg.qq.pair_code
    import secrets as _secrets
    code = f"{_secrets.randbelow(900000) + 100000}"
    store.update({"qq": {"pair_code": code}})
    log("info", f"已生成配对码 {code}，在 QQ 私聊里发这 6 位数字即可绑定主人")
    return code


class Supervisor:
    """机器人实例：Brain + 通道（OneBot 协议端 / QQ 官方机器人），可热重启。"""

    def __init__(self) -> None:
        self.brain: Brain | None = None
        self.client: Any = None
        self.started_at: float = 0.0
        self._carry = None
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return bool(self.client and self.client.state.status in ("online", "connecting"))

    async def start(self) -> dict:
        async with self._lock:
            if self.running:
                return self.status()
            cfg = store.load()
            brain = Brain(log, previous=self._carry)
            if cfg.qq.platform == "official":
                if not cfg.qq.app_id or not cfg.qq.app_secret:
                    raise HTTPException(400, "请先填写官方机器人的 AppID 与 AppSecret")
                _ensure_pair_code(cfg)
                client = OfficialBot(
                    app_id=cfg.qq.app_id,
                    app_secret=cfg.qq.app_secret,
                    api_base=cfg.qq.api_base,
                    token_url=cfg.qq.token_url,
                    sandbox=cfg.qq.sandbox,
                    on_event=brain.handle,
                    on_log=log,
                )
            else:
                if not cfg.qq.ws_url:
                    raise HTTPException(400, "请先填写协议端地址")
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
            if self.brain:
                self._carry = self.brain.stats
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
            "platform": cfg.qq.platform,
            "app_id": cfg.qq.app_id,
            "owner_id": cfg.qq.owner_id,
            "pair_code": cfg.qq.pair_code if cfg.qq.platform == "official" else "",
            "mode": "chat",
            "work_mode_enabled": False,
            "stats": self.brain.stats.snapshot() if self.brain else {},
            "uptime_sec": int(time.time() - self.started_at) if self.started_at else 0,
        }


sup = Supervisor()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = store.load()
    log("info", f"QQ AI 助手 v{VERSION} 已就绪（设置面板 http://127.0.0.1:45348）")
    ready = ((cfg.qq.platform == "official" and cfg.qq.app_id and cfg.qq.app_secret) or
             (cfg.qq.platform == "onebot" and cfg.qq.ws_url and
              (cfg.qq.account or cfg.qq.login_mode == "qrcode")))
    if cfg.qq.auto_connect and ready:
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
        "platform": cfg.qq.platform,
        "personas": [{k: v for k, v in p.items() if k != "prompt"} for p in PRESETS],
        "tts": TTSEngine().status(),
        "stickers": StickerLibrary(cfg.capability.sticker_dir).count(),
        "python": sys.version.split()[0],
        "memory": memory.stats(),
        "media": MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir).counts(),
        "endpoints": {"settings": "http://127.0.0.1:45348", "docs": "/docs"},
        "features": {
            "voice": TTSEngine().available,
            "image_send": cfg.media.send_image,
            "video_send": cfg.media.send_video,
            "image_gen": ImageGenerator(cfg.image_gen).ready,
            "memory": cfg.memory.enabled,
        },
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
    """设置页「确认」按钮：校验凭据 → 试模型 → 试通道，全部通过则自动上线。"""
    patch = await request.json()
    try:
        cfg = store.update(patch)
    except ValueError as exc:
        raise HTTPException(422, str(exc))

    steps = []
    channel_ok = False

    if cfg.qq.platform == "official":
        steps.append({
            "name": "AppID",
            "ok": bool(cfg.qq.app_id),
            "detail": cfg.qq.app_id or "请填写开放平台机器人的 AppID",
        })
        res = await probe_official(cfg.qq.app_id, cfg.qq.app_secret, api_base=cfg.qq.api_base,
                                   token_url=cfg.qq.token_url, sandbox=cfg.qq.sandbox)
        channel_ok = bool(res.get("ok"))
        steps.append({
            "name": "机器人凭据",
            "ok": channel_ok,
            "detail": (f"{res.get('nickname') or 'token 有效'} · {res.get('message', '')}"[:120]
                       if channel_ok else res.get("message", "校验失败")),
        })
    else:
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
        qq_res = await probe(cfg.qq.ws_url, cfg.qq.access_token)
        channel_ok = bool(qq_res.get("ok"))
        steps.append({
            "name": "QQ 协议端",
            "ok": channel_ok,
            "detail": (f"已连通 {qq_res.get('nickname', '')} {qq_res.get('self_id', '')}".strip()
                       if channel_ok else
                       f"{qq_res.get('message')} · 请先启动 NapCat 并开启 WebSocket"),
        })

    # 模型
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

    hard_ok = channel_ok and all(s["ok"] for s in steps if not s.get("soft"))
    started = False
    if channel_ok:
        try:
            await sup.restart()
            started = True
            steps.append({"name": "启动机器人", "ok": True, "detail": "消息通道已上线"})
            if cfg.qq.platform == "official" and cfg.qq.owner_only and not store.load().qq.owner_id:
                steps.append({"name": "绑定主人", "ok": True,
                              "detail": f"在 QQ 私聊里发配对码 {store.load().qq.pair_code}"})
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
    if cfg.qq.platform == "official":
        return await probe_official(cfg.qq.app_id, cfg.qq.app_secret, api_base=cfg.qq.api_base,
                                    token_url=cfg.qq.token_url, sandbox=cfg.qq.sandbox)
    return await probe(cfg.qq.ws_url, cfg.qq.access_token)


@app.post("/api/qq/pair")
async def qq_pair(request: Request):
    """重新生成配对码 / 解除当前绑定（只影响本机的 owner_id，不动账号）。"""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    if body.get("unbind"):
        store.update({"qq": {"owner_id": "", "pair_code": ""}})
        log("warn", "已解除主人绑定")
    code = _ensure_pair_code(store.load())
    return {"ok": True, "pair_code": code, "owner_id": store.load().qq.owner_id}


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


# --------------------------------------------------------------------------- #
# 记忆
# --------------------------------------------------------------------------- #
@app.get("/api/memory/sessions")
async def memory_sessions():
    return {"items": memory.list_sessions(), "stats": memory.stats()}


@app.get("/api/memory/sessions/{sid}")
async def memory_session_detail(sid: int):
    row = memory.get_session(sid)
    if not row:
        raise HTTPException(404, "会话不存在")
    return {
        "session": row,
        "summary": memory.summary(sid),
        "facts": memory.facts(sid),
        "messages": memory.messages(sid, limit=120),
    }


@app.post("/api/memory/facts")
async def memory_add_fact(request: Request):
    body = await request.json()
    sid = int(body.get("session_id") or 0)
    content = str(body.get("content") or "").strip()
    if not sid or not content:
        raise HTTPException(422, "缺少 session_id 或内容")
    if not memory.get_session(sid):
        raise HTTPException(404, "会话不存在")
    fid = memory.add_fact(sid, content)
    log("info", f"新增记忆点：{content[:24]}")
    return {"ok": True, "id": fid, "facts": memory.facts(sid)}


@app.delete("/api/memory/facts/{fid}")
async def memory_delete_fact(fid: int):
    memory.delete_fact(fid)
    return {"ok": True}


@app.post("/api/memory/sessions/{sid}/clear")
async def memory_clear_session(sid: int):
    memory.clear_session(sid)
    log("info", "已清空一段对话记忆")
    return {"ok": True}


@app.delete("/api/memory/sessions/{sid}")
async def memory_delete_session(sid: int):
    memory.delete_session(sid)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 媒体库
# --------------------------------------------------------------------------- #
@app.get("/api/media")
async def media_list(kind: str = "image"):
    if kind not in ("image", "video"):
        raise HTTPException(422, "kind 只能是 image 或 video")
    cfg = store.load()
    lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
    return {"items": lib.list(kind), "counts": lib.counts()}


@app.get("/api/media/file")
async def media_file(kind: str, name: str):
    if kind not in ("image", "video"):
        raise HTTPException(422, "kind 只能是 image 或 video")
    cfg = store.load()
    lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
    target = lib._folder(kind) / Path(name).name
    if not target.exists() or not target.is_file():
        raise HTTPException(404, "素材不存在")
    return FileResponse(target)


@app.post("/api/media/upload")
async def media_upload(request: Request):
    body = await request.json()
    kind = body.get("kind") or "image"
    if kind not in ("image", "video"):
        raise HTTPException(422, "kind 只能是 image 或 video")
    try:
        blob = base64.b64decode(body.get("data_base64") or "")
    except Exception:
        raise HTTPException(422, "数据不是合法的 base64")
    cfg = store.load()
    lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
    try:
        item = lib.add(kind, body.get("name") or f"{kind}.png", blob)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    log("info", f"媒体库新增 {item['name']}（{item['size_kb']}KB）")
    return {"ok": True, "item": item, "counts": lib.counts()}


@app.post("/api/media/delete")
async def media_delete(request: Request):
    body = await request.json()
    kind = body.get("kind") or "image"
    name = body.get("name") or ""
    cfg = store.load()
    lib = MediaLibrary(cfg.media.images_dir, cfg.media.videos_dir)
    ok = lib.delete(kind, name)
    return {"ok": ok, "counts": lib.counts()}


@app.post("/api/media/test-gen")
async def media_test_gen():
    cfg = store.load()
    gen = ImageGenerator(cfg.image_gen)
    if not gen.ready:
        return {"ok": False, "message": "请先填接口、Key 和模型，并打开开关"}
    path, err = await gen.generate("一只坐在窗台上的橘猫，水彩插画风格")
    if not path:
        return {"ok": False, "message": err[:200]}
    rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    return {"ok": True, "file": str(rel), "size_kb": round(path.stat().st_size / 1024, 1)}
