"""配置模型与本地加密存储。

账号密码 / API Key / Access Token 一律加密后落盘（Fernet，密钥文件与配置分离，
权限 0600），读取接口只返回掩码，明文不会出现在日志里。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_FILE = DATA_DIR / "config.json"
KEY_FILE = DATA_DIR / ".secret.key"
LOG_DIR = DATA_DIR / "logs"

MASK = "••••••••"


# --------------------------------------------------------------------------- #
# 加密层
# --------------------------------------------------------------------------- #
def _key() -> bytes:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if KEY_FILE.exists():
        return KEY_FILE.read_bytes().strip()
    key = base64.urlsafe_b64encode(hashlib.sha256(secrets.token_bytes(32)).digest())
    KEY_FILE.write_bytes(key)
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass
    return key


_fernet = Fernet(_key())
_lock = threading.RLock()


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    return "enc:v1:" + _fernet.encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    if not token.startswith("enc:v1:"):
        # 兼容手工写进配置文件的明文，读取时自动升级
        return token
    try:
        return _fernet.decrypt(token[7:].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return MASK
    return f"{value[:2]}{MASK}{value[-2:]}"


# --------------------------------------------------------------------------- #
# 配置模型
# --------------------------------------------------------------------------- #
class QQConfig(BaseModel):
    """QQ 账号与协议端（OneBot v11）连接参数。"""

    account: str = ""
    password: str = ""  # 落盘加密
    login_mode: Literal["password", "qrcode"] = "password"
    protocol: Literal["napcat", "lagrange", "custom"] = "napcat"
    ws_url: str = "ws://127.0.0.1:3001"
    http_url: str = "http://127.0.0.1:3000"
    access_token: str = ""  # 落盘加密
    auto_connect: bool = True

    private_enabled: bool = True
    groups_enabled: bool = True
    group_need_at: bool = True
    whitelist: list[str] = Field(default_factory=list)
    reply_delay_ms: int = 600

    @field_validator("account")
    @classmethod
    def _check_account(cls, v: str) -> str:
        v = v.strip()
        if v and (not v.isdigit() or not 5 <= len(v) <= 12):
            raise ValueError("QQ 号应为 5~12 位数字")
        return v

    @field_validator("ws_url")
    @classmethod
    def _check_ws(cls, v: str) -> str:
        v = v.strip()
        if v and not v.startswith(("ws://", "wss://")):
            raise ValueError("WebSocket 地址需以 ws:// 或 wss:// 开头")
        return v


class AIConfig(BaseModel):
    """OpenAI 兼容接口（可接豆包 / DeepSeek / OpenAI / 本地 Ollama 等）。"""

    base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    api_key: str = ""  # 落盘加密
    model: str = ""
    vision_model: str = ""
    temperature: float = 0.8
    max_tokens: int = 512
    history_turns: int = 8
    timeout: float = 60.0


class PersonaConfig(BaseModel):
    preset_id: str = "warm"
    nickname: str = "小助手"
    custom_prompt: str = ""
    tone: int = 55  # 0 冷静克制 —— 100 热情外放
    use_emoji: bool = True
    length: Literal["short", "medium", "long"] = "medium"
    catchphrase: str = ""


class CapabilityConfig(BaseModel):
    voice_reply: bool = False
    voice_name: str = "zh-CN-XiaoxiaoNeural"
    voice_rate: str = "+0%"
    voice_probability: int = 35
    image_understand: bool = True
    sticker_reply: bool = True
    sticker_dir: str = "data/stickers"
    split_long: bool = True
    max_bubble_chars: int = 180


class AppConfig(BaseModel):
    version: int = 1
    qq: QQConfig = Field(default_factory=QQConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)
    capability: CapabilityConfig = Field(default_factory=CapabilityConfig)
    # 产品约束：本插件只提供普通聊天模式，工作模式不对外开放
    mode: Literal["chat"] = "chat"
    work_mode_enabled: bool = False
    onboarding_done: bool = False


_SECRET_FIELDS = ("password", "api_key", "access_token")


class ConfigStore:
    def __init__(self, path: Path = CONFIG_FILE) -> None:
        self.path = path
        self._cache: AppConfig | None = None

    # -- 读写 ------------------------------------------------------------- #
    def load(self) -> AppConfig:
        with _lock:
            if self._cache is not None:
                return self._cache
            if not self.path.exists():
                self._cache = AppConfig()
                return self._cache
            raw = json.loads(self.path.read_text("utf-8"))
            for section, field in (
                ("qq", "password"),
                ("qq", "access_token"),
                ("ai", "api_key"),
            ):
                if isinstance(raw.get(section), dict):
                    raw[section][field] = decrypt(raw[section].get(field, ""))
            self._cache = AppConfig.model_validate(raw)
            return self._cache

    def save(self, cfg: AppConfig) -> AppConfig:
        with _lock:
            payload = cfg.model_dump()
            payload["qq"]["password"] = encrypt(cfg.qq.password)
            payload["qq"]["access_token"] = encrypt(cfg.qq.access_token)
            payload["ai"]["api_key"] = encrypt(cfg.ai.api_key)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._cache = cfg
            return cfg

    def update(self, patch: dict) -> AppConfig:
        """合并前端提交的片段；掩码值表示"不修改"。"""
        cfg = self.load().model_copy(deep=True)
        for section in ("qq", "ai", "persona", "capability"):
            chunk = patch.get(section)
            if not isinstance(chunk, dict):
                continue
            target = getattr(cfg, section)
            for key, value in chunk.items():
                if key not in target.model_fields:
                    continue
                if key in _SECRET_FIELDS and (value is None or MASK in str(value)):
                    continue
                setattr(target, key, value)
        if "onboarding_done" in patch:
            cfg.onboarding_done = bool(patch["onboarding_done"])
        cfg.mode = "chat"
        cfg.work_mode_enabled = False
        return self.save(cfg)

    # -- 对外视图 ---------------------------------------------------------- #
    def public(self) -> dict:
        raw = self.load()
        cfg = raw.model_dump()
        cfg["qq"]["password"] = mask(raw.qq.password)
        cfg["qq"]["access_token"] = mask(raw.qq.access_token)
        cfg["ai"]["api_key"] = mask(raw.ai.api_key)
        cfg["qq"]["has_password"] = bool(raw.qq.password)
        cfg["ai"]["has_api_key"] = bool(raw.ai.api_key)
        return cfg


store = ConfigStore()
